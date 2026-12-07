import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from achichi_notifier import control
from achichi_notifier import destinations as dests
from achichi_notifier import notifier, post_edits, render
from achichi_notifier.discord_api import DiscordError
from achichi_notifier.state import FileStateStore, State
from achichi_notifier.youtube import Post

from test_notifier import FakeDiscordClient, FakeYouTube, _cfg, _state, fake_youtube  # noqa: F401

SECRET = "ひみつの本文"
EDIT = render.HEADLINES["member_post_edit"]
MAIN, OWN, FRIEND, OLD = "1", "700", "500", "600"
TAKERS = [MAIN, FRIEND, OWN]  # every destination taking edits, in sending order
MARK = "1 日前（編集済み）"
KEY = post_edits.make_key("t")  # the `wired` config's bot token


class Remembering(FakeDiscordClient):
    """Discord whose channels keep what was sent (the "already posted?" check sees it)."""

    def recent_urls(self, channel_id, limit=50):
        return {p["embeds"][0]["url"] for d in FakeDiscordClient.instances
                for c, p in d.sent if c == channel_id and p.get("embeds")}


@pytest.fixture
def wired(monkeypatch, tmp_path):
    FakeDiscordClient.instances = []
    FakeDiscordClient.history = {}
    monkeypatch.setattr(notifier, "DiscordClient", Remembering)
    monkeypatch.setattr(notifier, "make_store", lambda cfg, discord: FileStateStore(tmp_path / "state.json"))
    return _cfg(tmp_path, discord_token="t", state_backend="discord", state_channel_id="999")


def _member(post_id="UgkxMEMBER1", text=SECRET, age="1 日前", **kw):
    return Post(post_id, text=text, members_only=True, published_text=age, **kw)


def _view(*posts):
    """The member's view: these members-only posts and every public one."""
    FakeYouTube.member_posts = [*posts, *FakeYouTube.public_posts]


def _with_destinations(tmp_path):
    store = FileStateStore(tmp_path / "state.json")
    state = store.load()
    state.destinations = {
        "own": {"channels": {"default": OWN}, "kinds": list(dests.DEFAULT_KINDS)},
        "friend": {"channels": {"default": FRIEND}, "kinds": list(dests.DEFAULT_KINDS)},
        # saved before edits were a default kind (or with --kinds leaving them out)
        "old": {"channels": {"default": OLD}, "kinds": [k for k in dests.DEFAULT_KINDS if k != "member_post_edit"]},
    }
    state.destinations_updated = "2099-01-01T00:00:00+00:00"
    store.save(state)


def _sent(headline=EDIT):
    return [(c, p) for d in FakeDiscordClient.instances for c, p in d.sent if headline in p.get("content", "")]


def _sent_to(channel, headline=EDIT):
    return [p for c, p in _sent(headline) if c == channel]


def _runs(wired, times=2):
    return [notifier.run(wired, role="primary") for _ in range(times)]


def _seeded(wired, tmp_path, *posts):
    _view(*posts)
    notifier.run(wired, role="primary")  # seeds posts; every members-only post is only remembered
    _with_destinations(tmp_path)
    notifier.run(wired, role="primary")
    assert not _sent()


def _link(post, number):
    return f"https://www.youtube.com/post/{post.post_id}#edit-{number}-{post_edits.version(post_edits.parts(post, KEY))}"


def test_an_edit_goes_to_every_destination_taking_it_and_shows_no_content(wired, tmp_path, caplog, monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    _seeded(wired, tmp_path, _member())
    edited = _member(text="書き直した" + SECRET, age=MARK)
    _view(edited)
    with caplog.at_level(logging.INFO):
        notifier.run(wired, role="primary")
        assert not _sent()  # seen once: confirmed by the next run (a passing glitch is never sent)
        notifier.run(wired, role="primary")
    sent = _sent()
    assert [c for c, _ in sent] == TAKERS  # main and the friends' servers too, never one leaving it out
    for _, payload in sent:
        embed = payload["embeds"][0]
        assert embed["url"] == _link(edited, 1)
        assert embed["fields"] == [{"name": "変わったところ", "value": "本文", "inline": False}]
        assert SECRET not in str(payload) and payload["allowed_mentions"] == {"parse": []}
    assert "UgkxMEMBER1" not in caplog.text and SECRET not in caplog.text
    _runs(wired)
    assert len(_sent()) == len(TAKERS)  # announced once


def test_the_shared_state_holds_keyed_hashes_only(wired, tmp_path):
    _view(_member(video_id="vid00000001"))
    notifier.run(wired, role="primary")
    entry = _state(tmp_path)["post_edits"]["UgkxMEMBER1"]
    unkeyed = post_edits.parts(_member(video_id="vid00000001"), post_edits.make_key(None))
    assert SECRET not in str(entry) and "vid00000001" not in str(entry)
    assert all(entry[k] != unkeyed[k] for k in post_edits.PARTS)  # a guess needs the bot token


def test_every_later_edit_is_announced_and_going_back_to_an_earlier_version_too(wired, tmp_path):
    first, second = _member(), _member(text="2", age=MARK)
    _seeded(wired, tmp_path, first)
    for post in (second, replace(first, published_text=MARK), second):
        _view(post)
        _runs(wired)
    links = [_link(second, 1), _link(first, 2), _link(second, 3)]
    for channel in TAKERS:
        assert [p["embeds"][0]["url"] for p in _sent_to(channel)] == links


def test_which_part_changed_is_named(wired, tmp_path):
    _seeded(wired, tmp_path, _member(image_url="https://yt3.ggpht.com/abc=s640"))
    _view(_member(image_url="https://yt3.ggpht.com/def=s640", age=MARK))
    _runs(wired)
    assert [p["embeds"][0]["fields"][0]["value"] for _, p in _sent()] == ["画像"] * len(TAKERS)


def test_the_same_image_at_another_size_or_host_is_no_edit(wired, tmp_path):
    _seeded(wired, tmp_path, _member(image_url="https://yt3.ggpht.com/abc=s640"))
    _view(_member(image_url="https://yt3.googleusercontent.com/abc=s1080-c", age=MARK))
    _runs(wired)
    assert not _sent()


def test_a_change_seen_in_one_run_only_is_never_announced(wired, tmp_path):
    _seeded(wired, tmp_path, _member(video_id="vid00000001", age=MARK))
    _view(_member(age=MARK))  # the attachment did not come through this once
    notifier.run(wired, role="primary")
    _view(_member(video_id="vid00000001", age=MARK))
    _runs(wired)
    assert not _sent()


def test_a_change_without_the_edited_mark_is_only_remembered(wired, tmp_path):
    _seeded(wired, tmp_path, _member())
    _view(_member(text="ページの描き方が変わった"))
    _runs(wired)
    assert not _sent()
    _view(_member(text="ページの描き方が変わった", age=MARK))
    _runs(wired)
    assert not _sent()  # the new version is the remembered one now


def test_many_posts_changing_at_once_are_not_announced_marked_or_not(wired, tmp_path):
    ids = [f"UgkxMEMBER{i}" for i in range(4)]
    _seeded(wired, tmp_path, *[_member(i, age=MARK if i in ids[:2] else "1 日前") for i in ids])
    _view(*[_member(i, text="x" + SECRET, age=MARK if i in ids[:2] else "1 日前") for i in ids])
    _runs(wired, 3)
    assert not _sent()


def test_a_new_post_already_marked_edited_is_announced_as_new_only(wired, tmp_path):
    _seeded(wired, tmp_path, _member())
    _view(_member("UgkxBRANDNEW", age="1 分前（編集済み）"), _member())
    _runs(wired)
    assert not _sent() and [c for c, _ in _sent(render.HEADLINES["member_post"])] == [MAIN, FRIEND, OLD, OWN]


class Failing(Remembering):
    status = None  # HTTP status the channels in `channels` answer with (None: they work)
    channels = set(TAKERS)

    def send(self, channel_id, payload, files=None):
        if channel_id in Failing.channels and Failing.status:
            raise DiscordError(f"POST -> HTTP {Failing.status}", status=Failing.status)
        return super().send(channel_id, payload, files)


@pytest.fixture
def failing(monkeypatch):
    monkeypatch.setattr(notifier, "DiscordClient", Failing)
    Failing.status, Failing.channels = None, set(TAKERS)
    return Failing


def test_an_edit_that_reached_no_destination_is_announced_next_run(wired, tmp_path, failing):
    _seeded(wired, tmp_path, _member())
    failing.status = 503
    _view(_member(text="新しい", age=MARK))
    assert _runs(wired) == [0, 1]  # the second run found it confirmed and could not deliver it
    assert not _sent() and _state(tmp_path)["post_edits"]["UgkxMEMBER1"].get("next")
    failing.status = None
    _runs(wired)
    assert [c for c, _ in _sent()] == TAKERS
    assert "next" not in _state(tmp_path)["post_edits"]["UgkxMEMBER1"]


def test_an_edit_one_server_missed_is_resent_there_only(wired, tmp_path, failing, caplog):
    _seeded(wired, tmp_path, _member())
    failing.status, failing.channels = 503, {FRIEND}
    _view(_member(text="新しい", age=MARK))
    _runs(wired)
    assert [c for c, _ in _sent()] == [MAIN, OWN]
    entry = _state(tmp_path)["post_edits"]["UgkxMEMBER1"]
    assert "next" not in entry and entry["n"] == 1  # delivered somewhere: settled, not found again
    failing.status = None
    with caplog.at_level(logging.INFO):
        _runs(wired)
    assert [c for c, _ in _sent()] == [MAIN, OWN, FRIEND]  # the friend's server got it, nobody twice
    assert all(p["embeds"][0]["url"] == _link(_member(text="新しい", age=MARK), 1) for _, p in _sent())
    assert "UgkxMEMBER1" not in caplog.text


def test_an_edit_waiting_for_delivery_is_not_lost_to_the_many_at_once_rule(wired, tmp_path, failing):
    ids = [f"UgkxMEMBER{i}" for i in range(3)]
    _seeded(wired, tmp_path, *[_member(i) for i in ids])
    failing.status = 503
    for n in range(1, 4):  # one edit after another while every server is unreachable
        _view(*[_member(i, text="新" + SECRET if k < n else SECRET, age=MARK if k < n else "1 日前")
                for k, i in enumerate(ids)])
        _runs(wired)
    failing.status = None
    _runs(wired)
    for channel in TAKERS:
        assert sorted(p["embeds"][0]["url"].split("#")[0][-11:] for p in _sent_to(channel)) == ids


def test_an_undeliverable_edit_is_given_up_after_max_age(wired, tmp_path, failing):
    _seeded(wired, tmp_path, _member())
    failing.status = 403  # e.g. the bot lost access everywhere
    _view(_member(text="新しい", age=MARK))
    assert _runs(wired) == [0, 1]
    store = FileStateStore(tmp_path / "state.json")
    state = store.load()
    state.post_edits["UgkxMEMBER1"]["found"] = (datetime.now(timezone.utc) - timedelta(hours=73)).isoformat()
    store.save(state)
    assert _runs(wired) == [0, 0]
    assert "next" not in _state(tmp_path)["post_edits"]["UgkxMEMBER1"] and not _sent()


def test_an_edit_no_destination_takes_is_settled_silently(wired, tmp_path, monkeypatch):
    # Not possible today (main takes every kind), but nothing may wait forever for a taker.
    monkeypatch.setattr(dests, "main_destination", lambda cfg: dests.Destination(
        name=dests.MAIN, channels=dict(cfg.channel_ids), kinds=set(dests.KIND_CHOICES) - {"member_post_edit"}))
    _view(_member())
    _runs(wired)
    _view(_member(text="新しい", age=MARK))
    _runs(wired)
    entry = _state(tmp_path)["post_edits"]["UgkxMEMBER1"]
    assert not _sent() and "next" not in entry and entry["n"] == 1
    assert post_edits.version(entry) == post_edits.version(post_edits.parts(_member(text="新しい"), KEY))


def test_a_stopped_bot_logs_no_members_only_post_id(wired, tmp_path, caplog, monkeypatch):
    _seeded(wired, tmp_path, _member())
    _view(_member(text="新しい", age=MARK))
    notifier.run(wired, role="primary")
    monkeypatch.setattr(control, "pause_reason", lambda cfg, discord: "stop コマンド")
    with caplog.at_level(logging.INFO):
        notifier.run(wired, role="primary")
    assert "did not send the member_post_edit" in caplog.text and "UgkxMEMBER1" not in caplog.text
    assert not _sent()


def test_every_destination_takes_edits_unless_its_kinds_leave_them_out():
    assert "member_post_edit" in dests.DEFAULT_KINDS and "member_post_edit" not in dests.OPT_IN_KINDS
    main = dests.Destination(name="main", channels={"default": "1"})
    stored = dests.Destination.from_dict("x", {"channels": {"default": "2"}})
    saved_before = dests.Destination.from_dict("y", {"channels": {"default": "3"},
                                                     "kinds": ["video", "member_post", "chat"]})
    assert main.wants("member_post_edit") and stored.wants("member_post_edit")
    assert not saved_before.wants("member_post_edit") and saved_before.wants("member_post")
    no_member_links = dests.Destination.from_dict("w", {"channels": {"default": "5"},
                                                        "kinds": ["post", "member_post_edit"]})
    assert not no_member_links.wants("member_post_edit")  # an edit links to a members-only post too
    assert main.mention_for("member_post_edit") is None  # no fallback to the members-only post's mention
    assert dests.Destination(name="z", channels={"default": "4"}, mentions={"member_post": "<@&9>"}
                             ).mention_for("member_post_edit") is None


def test_merge_keeps_the_newest_hashes_and_sighting_and_prune_drops_old_entries():
    now = datetime.now(timezone.utc)
    old, new = (now - timedelta(hours=2)).isoformat(), (now - timedelta(hours=1)).isoformat()
    mine = State(post_edits={"A": {"t": "1", "at": old, "seen": new}, "B": {"t": "b", "at": old, "seen": old}})
    theirs = State(post_edits={"A": {"t": "2", "at": new, "seen": old},
                               "C": {"t": "c", "at": old, "seen": (now - timedelta(days=40)).isoformat()}})
    mine.merge_from(theirs)
    assert mine.post_edits["A"] == {"t": "2", "at": new, "seen": new}
    mine.prune()
    assert set(mine.post_edits) == {"A", "B"}
    assert State.from_dict(mine.to_dict()).post_edits == mine.post_edits


def test_a_new_key_starts_over_quietly():
    state, now = State(), datetime.now(timezone.utc)
    post_edits.watch(state, [_member()], now, KEY)
    other = post_edits.make_key("a new token")
    for _ in range(2):
        assert post_edits.watch(state, [_member(text="x", age=MARK)], now, other) == []


def test_locked_teasers_are_skipped():
    state = State()
    locked = Post("UgkxLOCKED", members_only=True, published_text="1 日前")
    assert post_edits.watch(state, [locked, replace(locked, published_text=MARK)],
                            datetime.now(timezone.utc), KEY) == []
    assert not state.post_edits


def test_an_edit_undone_before_its_notice_is_no_longer_due():
    state, now = State(), datetime.now(timezone.utc)
    post_edits.watch(state, [_member()], now, KEY)
    for _ in range(2):
        found = post_edits.watch(state, [_member(text="x", age=MARK)], now, KEY)
    assert len(found) == 1
    assert post_edits.watch(state, [_member(age=MARK)], now, KEY) == []
    assert not {"next", "cand", "found"} & set(state.post_edits["UgkxMEMBER1"])

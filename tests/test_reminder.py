"""A slot of this channel about to begin gets one "⏰ まもなく配信が始まります" from the run nearest five
minutes before its start time, only where "reminder" is listed (a trial kind: the user's own server)
(notifier.Notifier._queue_reminders)."""

from datetime import datetime, timedelta, timezone

from achichi_notifier import destinations as dests
from achichi_notifier import notifier, render
from achichi_notifier.youtube import VideoRef

from test_live_start import SLOT, START, Discord, Watch, _now, _run, _sent, _set_listing, wired  # noqa: F401
from test_notifier import _state, _write_state, fake_youtube  # noqa: F401

SOON = render.HEADLINES["live_soon"]
MOVED = render.HEADLINES["live_reschedule"]
ID = "slot0000001"
OWN = "700"
RECENT = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()  # kept: tracking is pruned after 30 days


def _slot(video_id=ID, hint="upcoming", title="歌枠なのじゃ"):
    return VideoRef(video_id, {"streams"}, title=title, live_hint=hint, listed_start="x")


def _own(tmp_path, kinds=(*dests.DEFAULT_KINDS, "reminder")):
    state = _state(tmp_path)
    state.setdefault("destinations", {})["own"] = {"channels": {"default": OWN}, "kinds": list(kinds),
                                                   "enabled": True}
    state["destinations_updated"] = "2099-01-01T00:00:00+00:00"
    _write_state(tmp_path, state)


def _tracked(tmp_path, start, video_id=ID, **extra):
    """A slot announced earlier, waiting for its start at `start`."""
    state = _state(tmp_path)
    state["videos"][video_id] = RECENT
    state["live"][video_id] = {"scheduled": start.isoformat(), "done": None, "at": RECENT, "listed_start": "x",
                               **extra}
    _write_state(tmp_path, state)
    Watch.pages[video_id] = {"status": "upcoming", "scheduled": start}


def _soon(channel=OWN):
    return [p for c, p in Discord.posted if c == channel and p["content"] == SOON]


def _at(minutes):
    return (_now() + timedelta(minutes=minutes)).replace(microsecond=0)


def test_a_slot_about_to_begin_is_announced_once_where_reminders_are_listed(wired, tmp_path):  # noqa: F811
    _own(tmp_path)
    start = _at(6)
    _tracked(tmp_path, start)
    _set_listing(_slot())
    _run(wired)
    [soon] = _soon()
    embed = soon["embeds"][0]
    unix = int(start.timestamp())
    assert embed["url"] == f"https://www.youtube.com/watch?v={ID}#soon-{unix}" and embed["title"] == "歌枠なのじゃ"
    assert embed["fields"][0]["name"] == "開始予定" and embed["fields"][0]["value"].startswith(f"<t:{unix}:F>")
    assert embed["image"]["url"] == f"https://i.ytimg.com/vi/{ID}/hqdefault.jpg"
    assert _soon("1") == []  # main never gets it (a trial kind)
    _run(wired)
    assert len(_soon()) == 1  # once


def test_only_from_the_run_nearest_five_minutes_before(wired, tmp_path):  # noqa: F811
    _own(tmp_path)
    _tracked(tmp_path, _at(8))  # the next run (in 5 minutes) is nearer
    _set_listing(_slot())
    _run(wired)
    assert _soon() == []
    _tracked(tmp_path, _at(-1))  # its time passed and it has not begun: too late to say "soon"
    _run(wired)
    assert _soon() == []


def test_a_moved_start_gets_a_reminder_for_its_new_time(wired, tmp_path):  # noqa: F811
    _own(tmp_path)
    _tracked(tmp_path, _at(6))
    _set_listing(_slot())
    _run(wired)
    Watch.pages[ID] = {"status": "upcoming", "scheduled": _at(4)}  # moved a little earlier
    _run(wired)
    soons = _soon()
    assert len(soons) == 2 and soons[1]["embeds"][0]["url"].endswith(f"#soon-{int(_at(4).timestamp())}")
    assert [p["content"] for c, p in Discord.posted if c == OWN and p["content"] == MOVED]  # and the move itself


def test_no_reminder_when_its_slot_notice_goes_out_in_the_same_run(wired, tmp_path):  # noqa: F811
    _own(tmp_path)
    _set_listing(_slot())
    Watch.pages = {ID: {"status": "upcoming", "scheduled": _at(6)}}
    _run(wired)
    assert _sent(ID, OWN) == [SLOT] and _soon() == []
    _run(wired)
    assert _soon() == []  # its slot notice already said when


def test_no_reminder_once_the_stream_is_on_air(wired, tmp_path):  # noqa: F811
    _own(tmp_path)
    _tracked(tmp_path, _at(6))
    _set_listing(_slot(hint="live"))
    Watch.pages[ID] = {"status": "live", "started": _now()}
    _run(wired)
    assert _sent(ID, OWN) == [START] and _soon() == []


def test_a_reminder_that_reached_nobody_is_sent_next_run(wired, tmp_path):  # noqa: F811
    _own(tmp_path)
    _tracked(tmp_path, _at(6))
    _set_listing(_slot())
    Discord.fail = {OWN: 503}
    _run(wired)
    assert _soon() == []
    Discord.fail = {}
    _run(wired)
    assert len(_soon()) == 1


def test_destinations_not_listing_reminders_never_get_one(wired, tmp_path):  # noqa: F811
    _own(tmp_path, kinds=dests.DEFAULT_KINDS)
    _tracked(tmp_path, _at(6))
    _set_listing(_slot())
    _run(wired)
    assert not [p for _, p in Discord.posted if p["content"] == SOON]


def test_free_chat_and_watched_streams_get_no_reminder(wired, tmp_path):  # noqa: F811
    _own(tmp_path)
    _tracked(tmp_path, _at(6), video_id="collab00001", external=True, reg=RECENT, checked=RECENT)
    _set_listing(_slot(video_id="freechat001", title="【フリーチャット】"))
    Watch.pages["freechat001"] = {"status": "upcoming", "scheduled": _at(6)}
    _run(wired)
    assert _soon() == [] and _soon("1") == []


def test_reminder_is_a_trial_kind_for_the_own_server():
    assert "reminder" in dests.TRIAL_KINDS and "reminder" in dests.KIND_CHOICES
    assert "reminder" not in dests.DEFAULT_KINDS and "reminder" not in dests.MAIN_KINDS
    assert dests.kind_key("live_soon") == "reminder" and render.GROUPS["live_soon"] == "live"


def test_preview_shows_the_next_slot_as_its_reminder_will_look(wired, capsys):  # noqa: F811
    start = _at(300).replace(second=0)
    _set_listing(_slot(video_id="freechat001", title="【フリーチャット】"), _slot())
    Watch.pages = {ID: {"status": "upcoming", "scheduled": start},
                   "freechat001": {"status": "upcoming", "scheduled": start - timedelta(hours=1)}}
    assert notifier.preview(wired, only={"reminder"}) == 0
    out = capsys.readouterr().out
    assert "--- [preview] live_soon" in out and SOON in out and f"<t:{int(start.timestamp())}:F>" in out
    assert "freechat001" not in Watch.fetched and Discord.posted == []


def test_a_slot_no_longer_listed_or_unreadable_gets_no_reminder(wired, tmp_path):  # noqa: F811
    _own(tmp_path)
    _tracked(tmp_path, _at(6))
    _set_listing()  # deleted, made private or replaced: its stored time is all there is
    _run(wired)
    assert _soon() == [] and Watch.fetched == []
    _set_listing(_slot())
    Watch.pages[ID] = {"status": "blocked"}  # listed, but its page says nothing now
    _run(wired)
    assert _soon() == []


def test_a_slot_replaced_by_a_new_one_gets_one_reminder(wired, tmp_path):  # noqa: F811
    _own(tmp_path)
    _tracked(tmp_path, _at(6))  # the old slot, no longer listed
    _tracked(tmp_path, _at(6), video_id="slotNEW0001")
    _set_listing(_slot(video_id="slotNEW0001"))
    _run(wired)
    [soon] = _soon()
    assert "slotNEW0001" in soon["embeds"][0]["url"]


def test_once_also_when_the_duplicate_check_cannot_read_the_channel(wired, tmp_path, monkeypatch):  # noqa: F811
    from achichi_notifier.discord_api import DiscordError
    _own(tmp_path)
    start = _at(6)
    _tracked(tmp_path, start)
    _set_listing(_slot())
    _run(wired)
    assert _state(tmp_path)["live"][ID]["reminded"] == int(start.timestamp())

    def unreadable(self, channel_id, limit=50):
        raise DiscordError("GET messages -> HTTP 503", status=503)
    monkeypatch.setattr(Discord, "recent_notices", unreadable)
    _run(wired)
    monkeypatch.setattr(Discord, "recent_notices", lambda self, channel_id, limit=50: [])  # scrolled away
    _run(wired)
    assert len(_soon()) == 1


def test_a_tracked_slot_renamed_to_the_free_chat_gets_no_reminder(wired, tmp_path):  # noqa: F811
    _own(tmp_path)
    _tracked(tmp_path, _at(6))
    _set_listing(_slot(title="【フリーチャット】"))
    _run(wired)
    assert _state(tmp_path)["live"][ID]["done"] == "excluded" and _soon() == []


def test_no_reminder_when_it_goes_on_air_during_the_run(wired, tmp_path):  # noqa: F811
    _own(tmp_path)
    _tracked(tmp_path, _at(6))
    _set_listing(_slot())
    Watch.pages[ID] = {"status": "live", "started": _now() + timedelta(seconds=20)}  # after the run began
    _run(wired)
    assert _sent(ID, OWN) == [START] and _soon() == []


def test_a_reminder_left_for_one_destination_is_dropped_once_the_stream_began(wired, tmp_path):  # noqa: F811
    _own(tmp_path)
    state = _state(tmp_path)
    state["destinations"]["own2"] = {"channels": {"default": "800"}, "kinds": ["live", "reminder"], "enabled": True}
    _write_state(tmp_path, state)
    _tracked(tmp_path, _at(6))
    _set_listing(_slot())
    Discord.fail = {"800": 503}
    _run(wired)
    assert len(_soon()) == 1 and _soon("800") == []
    Discord.fail = {}
    _set_listing(_slot(hint="live"))
    Watch.pages[ID] = {"status": "live", "started": _now()}
    _run(wired)
    assert _soon("800") == [] and _sent(ID, "800") == [START]


def test_a_reminder_left_for_one_destination_is_dropped_once_its_start_time_passed(wired, tmp_path):  # noqa: F811
    _own(tmp_path)
    state = _state(tmp_path)
    state["destinations"]["own2"] = {"channels": {"default": "800"}, "kinds": ["live", "reminder"], "enabled": True}
    past = _at(-1).replace(second=0)
    unix = int(past.timestamp())
    state["videos"][ID] = RECENT
    state["live"][ID] = {"scheduled": past.isoformat(), "done": None, "at": RECENT, "listed_start": "x",
                         "reminded": unix}  # not begun yet, a minute late
    state["undelivered"] = {f"own2|soon|{ID}@{unix}": {
        "channel": "800", "payload": {"content": SOON, "embeds": [{"url": f"x#soon-{unix}"}]},
        "url": f"https://www.youtube.com/watch?v={ID}#soon-{unix}", "kind": "live_soon", "item_type": "soon",
        "first": _now().isoformat(), "tries": 1, "done": None, "lost": None, "reported": None}}
    _write_state(tmp_path, state)
    _set_listing(_slot())
    Watch.pages[ID] = {"status": "upcoming", "scheduled": past}
    _run(wired)
    assert _soon("800") == [] and _state(tmp_path)["undelivered"][f"own2|soon|{ID}@{unix}"]["done"]


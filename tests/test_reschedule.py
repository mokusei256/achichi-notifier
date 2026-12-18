"""A slot of this channel whose start time moved after its slot notice went out is announced once
(🕒, the old and the new time): the channel tab's way of writing the start time is watched every
run, and a change of it is confirmed on the watch page (notifier.Notifier._moved / _queue_moves)."""

from datetime import datetime, timedelta, timezone

from achichi_notifier import destinations as dests
from achichi_notifier import notifier, render
from achichi_notifier.youtube import VideoRef, parse_video_items

from test_live_start import SLOT, START, Discord, Watch, _now, _run, _sent, _set_listing, wired  # noqa: F401
from test_notifier import _state, _write_state, fake_youtube  # noqa: F401

MOVED = render.HEADLINES["live_reschedule"]
ID = "slot0000001"
RECENT = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()  # kept: tracking is pruned after 30 days


def _slot(listed, video_id=ID, title="歌枠なのじゃ", hint="upcoming"):
    return VideoRef(video_id, {"streams"}, title=title, live_hint=hint, listed_start=listed)


def _moves(channel="1"):
    return [p for c, p in Discord.posted if c == channel and p["content"] == MOVED]


def _ts(dt):
    return int(dt.timestamp())


def _setup(cfg, tmp_path, start, listed="2026/12/19 3:00 に公開予定"):
    """The slot is announced (📅) with this start time, as the tab writes it."""
    _set_listing(_slot(listed))
    Watch.pages = {ID: {"status": "upcoming", "scheduled": start}}
    _run(cfg)
    assert _sent(ID) == [SLOT]


def test_a_moved_start_is_announced_once_with_the_old_and_the_new_time(wired, tmp_path):  # noqa: F811
    start = (_now() + timedelta(hours=5)).replace(second=0, microsecond=0)
    _setup(wired, tmp_path, start)
    assert _state(tmp_path)["live"][ID]["listed_start"] == "2026/12/19 3:00 に公開予定"
    _run(wired)
    assert Watch.fetched == [] and _moves() == []  # the tab writes the same time: no look

    later = start + timedelta(hours=1, minutes=30)
    _set_listing(_slot("2026/12/19 4:30 に公開予定"))
    Watch.pages[ID] = {"status": "upcoming", "scheduled": later}
    _run(wired)
    assert Watch.fetched == [ID]
    [move] = _moves()
    embed = move["embeds"][0]
    assert embed["url"] == f"https://www.youtube.com/watch?v={ID}#start-1-{_ts(later)}"
    assert embed["title"] == "歌枠なのじゃ" and embed["footer"]["text"] == "YouTube・開始予定時刻の変更"
    assert embed["description"] == "開始予定が1時間30分遅くなりました。"
    assert [f["name"] for f in embed["fields"]] == ["変更前", "変更後"]
    assert embed["fields"][0]["value"] == f"<t:{_ts(start)}:F>"
    assert embed["fields"][1]["value"].startswith(f"<t:{_ts(later)}:F>")
    assert _state(tmp_path)["live"][ID]["scheduled"] == later.isoformat()

    _run(wired)
    assert Watch.fetched == [] and len(_moves()) == 1  # once

    earlier = start - timedelta(minutes=15)  # moved again: a notice of its own
    _set_listing(_slot("2026/12/19 2:45 に公開予定"))
    Watch.pages[ID] = {"status": "upcoming", "scheduled": earlier}
    _run(wired)
    second = _moves()[1]["embeds"][0]
    assert second["url"].endswith(f"#start-2-{_ts(earlier)}")
    assert second["description"] == "開始予定が1時間45分早くなりました。"
    assert second["fields"][0]["value"] == f"<t:{_ts(later)}:F>"


def test_the_tab_writing_the_time_differently_alone_sends_nothing(wired, tmp_path):  # noqa: F811
    start = _now() + timedelta(hours=5)
    _setup(wired, tmp_path, start)
    _set_listing(_slot("Scheduled for 12/19/26, 3:00 AM"))  # e.g. another time zone or language
    _run(wired)
    assert Watch.fetched == [ID] and _moves() == []
    _run(wired)
    assert Watch.fetched == []  # learned how the tab writes it now


def test_a_move_seen_in_the_start_window_is_announced_too(wired, tmp_path):  # noqa: F811
    start = _now() + timedelta(minutes=5)
    _setup(wired, tmp_path, start, listed=None)  # a listing that writes no time
    Watch.pages[ID] = {"status": "upcoming", "scheduled": start + timedelta(hours=1)}
    _run(wired)  # in the window of the old time: looked at for its start
    assert Watch.fetched == [ID] and _moves()[0]["embeds"][0]["description"] == "開始予定が1時間遅くなりました。"


def test_less_than_a_minute_is_no_move(wired, tmp_path):  # noqa: F811
    start = _now() + timedelta(hours=5)
    _setup(wired, tmp_path, start)
    _set_listing(_slot("2026/12/19 3:00 に公開予定 "))
    Watch.pages[ID] = {"status": "upcoming", "scheduled": start + timedelta(seconds=59)}
    _run(wired)
    assert Watch.fetched == [ID] and _moves() == []


def test_a_move_that_reached_nobody_goes_next_run_and_moves_add_up_until_then(wired, tmp_path):  # noqa: F811
    start = _now() + timedelta(hours=5)
    _setup(wired, tmp_path, start)
    Discord.fail = {"1": 503}
    _set_listing(_slot("A"))
    Watch.pages[ID] = {"status": "upcoming", "scheduled": start + timedelta(minutes=30)}
    _run(wired)
    assert _moves() == []
    _set_listing(_slot("B"))
    Watch.pages[ID] = {"status": "upcoming", "scheduled": start + timedelta(hours=2)}
    _run(wired)  # still failing: the two moves become one
    Discord.fail = {}
    _run(wired)
    [move] = _moves()
    assert move["embeds"][0]["fields"][0]["value"] == f"<t:{_ts(start)}:F>"
    assert move["embeds"][0]["description"] == "開始予定が2時間遅くなりました。"


def test_a_move_undone_before_its_notice_went_out_is_never_announced(wired, tmp_path):  # noqa: F811
    start = _now() + timedelta(hours=5)
    _setup(wired, tmp_path, start)
    Discord.fail = {"1": 503}
    _set_listing(_slot("A"))
    Watch.pages[ID] = {"status": "upcoming", "scheduled": start + timedelta(hours=1)}
    _run(wired)
    _set_listing(_slot("B"))
    Watch.pages[ID] = {"status": "upcoming", "scheduled": start}
    _run(wired)
    Discord.fail = {}
    _run(wired)
    assert _moves() == [] and "moved" not in _state(tmp_path)["live"][ID]


def test_a_stream_that_began_drops_its_move_notice(wired, tmp_path):  # noqa: F811
    start = _now() + timedelta(hours=5)
    _setup(wired, tmp_path, start)
    Discord.fail = {"1": 503}
    _set_listing(_slot("A"))
    Watch.pages[ID] = {"status": "upcoming", "scheduled": start - timedelta(hours=4, minutes=58)}
    _run(wired)
    Discord.fail = {}
    _set_listing(_slot(None, hint="live"))
    Watch.pages[ID] = {"status": "live", "started": _now()}
    _run(wired)
    assert _sent(ID) == [SLOT, START] and _moves() == []


def test_a_few_changed_slots_are_looked_at_per_run_besides_the_start_checks(wired, tmp_path):  # noqa: F811
    ids = [f"many{n:07d}" for n in range(notifier.START_RELOOKS + 2)]
    start = _now() + timedelta(hours=5)
    state = _state(tmp_path)
    for video_id in ids:
        state["videos"][video_id] = RECENT
        state["live"][video_id] = {"scheduled": start.isoformat(), "done": None, "at": RECENT,
                                   "listed_start": "old"}
    _write_state(tmp_path, state)
    _set_listing(*[_slot("new", video_id=v) for v in ids])
    Watch.pages = {v: {"status": "upcoming", "scheduled": start} for v in ids}
    _run(wired)
    assert len(Watch.fetched) == notifier.START_RELOOKS
    _run(wired)
    assert len(Watch.fetched) == 2
    _run(wired)
    assert Watch.fetched == [] and Discord.posted == []


def test_a_slot_from_before_this_version_is_looked_at_once(wired, tmp_path):  # noqa: F811
    start = _now() + timedelta(hours=5)
    state = _state(tmp_path)
    state["videos"][ID] = RECENT
    state["live"][ID] = {"scheduled": start.isoformat(), "done": None, "at": RECENT}
    _write_state(tmp_path, state)
    _set_listing(_slot("2026/12/19 3:00 に公開予定"))
    Watch.pages = {ID: {"status": "upcoming", "scheduled": start + timedelta(hours=1)}}
    _run(wired)  # its start time moved meanwhile: said now
    assert Watch.fetched == [ID] and len(_moves()) == 1
    _run(wired)
    assert Watch.fetched == []


def test_free_chat_and_watched_streams_get_no_move_notice(wired, tmp_path):  # noqa: F811
    start = _now() + timedelta(hours=5)
    state = _state(tmp_path)
    for video_id in ("freechat001", "collab00001"):
        state["videos"][video_id] = RECENT
    state["live"]["collab00001"] = {"scheduled": start.isoformat(), "done": None, "at": RECENT,
                                    "external": True, "reg": RECENT,
                                    "checked": _now().isoformat(), "listed_start": "old"}
    _write_state(tmp_path, state)
    _set_listing(_slot("new", video_id="freechat001", title="【フリーチャット】"), _slot("new", video_id="collab00001"))
    Watch.pages = {"freechat001": {"status": "upcoming", "scheduled": start + timedelta(hours=1)},
                   "collab00001": {"status": "upcoming", "scheduled": start + timedelta(hours=1)}}
    _run(wired)
    assert Watch.fetched == [] and _moves() == []


def test_the_listing_gives_the_start_time_text_of_upcoming_slots_only():
    def lockup(video_id, badge, texts):
        return {"lockupViewModel": {
            "contentId": video_id, "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
            "contentImage": {"thumbnailViewModel": {"overlays": [{"thumbnailBadgeViewModel": {"text": badge}}]}},
            "metadata": {"lockupMetadataViewModel": {
                "title": {"content": "t"},
                "metadata": {"contentMetadataViewModel": {"metadataRows": [
                    {"metadataParts": [{"text": {"content": t}} for t in texts]}]}}}}}}
    items = [lockup("upcoming001", "配信予定", ["301 人が待機中", "2026/12/18 2:15 に公開予定"]),
             lockup("archive0001", "1:02:03", ["40万", "22 時間前 に配信済み"]),
             lockup("onair000001", "ライブ", ["301 人が視聴中", "2026/12/18 2:15 に配信予定"]),  # on air
             {"videoRenderer": {"videoId": "oldstyle001", "title": {"simpleText": "t"},
                                "upcomingEventData": {"startTime": "1797586195"}}}]
    refs = {r.video_id: r for r in parse_video_items(items, "streams")}
    assert refs["upcoming001"].live_hint == "upcoming"
    assert refs["upcoming001"].listed_start == "2026/12/18 2:15 に公開予定"  # never the waiting count
    assert refs["archive0001"].listed_start is None
    assert refs["onair000001"].live_hint == "live" and refs["onair000001"].listed_start is None
    assert refs["oldstyle001"].listed_start == "unix 1797586195"
    merged = VideoRef("upcoming001", {"rss"})
    merged.merge(refs["upcoming001"])
    assert merged.listed_start == "2026/12/18 2:15 に公開予定"


def test_how_far_a_start_moved_is_said_in_days_hours_and_minutes():
    t = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
    assert render._shift(t, t + timedelta(minutes=15)) == "15分遅くなりました"
    assert render._shift(t, t - timedelta(days=2, minutes=5)) == "2日5分早くなりました"
    assert render._shift(t, t + timedelta(hours=1)) == "1時間遅くなりました"


def test_reschedule_is_an_ordinary_kind_taken_like_a_title_change():
    assert "reschedule" in dests.DEFAULT_KINDS and "reschedule" in dests.MAIN_KINDS
    assert "reschedule" in dests.MENTION_KINDS and "reschedule" not in dests.TRIAL_KINDS
    assert dests.kind_key("live_reschedule") == "reschedule" and render.GROUPS["live_reschedule"] == "live"


def test_preview_shows_an_example_on_the_next_open_slot(wired, capsys):  # noqa: F811
    start = (_now() + timedelta(hours=5)).replace(second=0, microsecond=0)
    _set_listing(_slot("x", video_id="freechat001", title="【フリーチャット】"), _slot("x"))
    Watch.pages = {ID: {"status": "upcoming", "scheduled": start},
                   "freechat001": {"status": "upcoming", "scheduled": start - timedelta(hours=1)}}
    assert notifier.preview(wired, only={"reschedule"}) == 0
    out = capsys.readouterr().out
    assert "見本です" in out and "--- [preview] live_reschedule" in out and MOVED in out
    assert f"<t:{_ts(start + timedelta(minutes=30))}:F>" in out and "開始予定が30分遅くなりました。" in out
    assert "【見本・実際の変更ではありません】" in out and "（見本）" in out  # seen by whoever reads it in Discord
    assert "freechat001" not in Watch.fetched and Discord.posted == []  # the free chat is never the example


def test_preview_without_an_open_slot_says_so(wired, caplog):  # noqa: F811
    _set_listing(_slot("x", video_id="freechat001", title="【フリーチャット】"))  # only the free chat is open
    assert notifier.preview(wired, only={"reschedule"}) == 1
    assert "reschedule: no open stream slot with a start time is listed" in caplog.text


def test_exactly_a_minute_is_a_move(wired, tmp_path):  # noqa: F811
    start = (_now() + timedelta(hours=5)).replace(second=0, microsecond=0)
    _setup(wired, tmp_path, start)
    _set_listing(_slot("2026/12/19 3:01 に公開予定"))
    Watch.pages[ID] = {"status": "upcoming", "scheduled": start + timedelta(minutes=1)}
    _run(wired)
    assert _moves()[0]["embeds"][0]["description"] == "開始予定が1分遅くなりました。"


def test_a_listing_that_writes_no_time_is_no_reason_to_look(wired, tmp_path):  # noqa: F811
    _setup(wired, tmp_path, _now() + timedelta(hours=5))
    _set_listing(_slot(None))
    _run(wired)
    assert Watch.fetched == []


def test_changed_slots_are_looked_at_besides_every_start_check(wired, tmp_path):  # noqa: F811
    soon = [f"soon{n:07d}" for n in range(notifier.LIVE_CHECKS_PER_RUN)]
    start = _now() + timedelta(minutes=5)  # in their window: looked at for their start
    state = _state(tmp_path)
    for video_id in [*soon, ID]:
        state["videos"][video_id] = RECENT
        state["live"][video_id] = {"scheduled": start.isoformat(), "done": None,
                                   "at": RECENT, "listed_start": "old"}
    state["live"][ID]["scheduled"] = (start + timedelta(hours=5)).isoformat()
    _write_state(tmp_path, state)
    _set_listing(*[_slot("old", video_id=v) for v in soon], _slot("new"))
    Watch.pages = {v: {"status": "upcoming", "scheduled": start} for v in soon}
    Watch.pages[ID] = {"status": "upcoming", "scheduled": start + timedelta(hours=6)}
    _run(wired)
    assert sorted(Watch.fetched) == sorted([*soon, ID]) and len(_moves()) == 1


def test_a_slot_given_up_and_then_put_off_is_announced_and_watched_again(wired, tmp_path):  # noqa: F811
    old = _now() - timedelta(hours=13)
    state = _state(tmp_path)
    state["videos"][ID] = RECENT
    state["live"][ID] = {"scheduled": old.isoformat(), "done": "stale", "at": RECENT,
                         "listed_start": "A"}
    _write_state(tmp_path, state)
    _set_listing(_slot("A"))
    _run(wired)
    assert Watch.fetched == []  # stale, the tab writes the same time: left alone
    later = (_now() + timedelta(days=2)).replace(second=0, microsecond=0)
    _set_listing(_slot("B"))
    Watch.pages = {ID: {"status": "upcoming", "scheduled": later}}
    _run(wired)
    assert Watch.fetched == [ID] and len(_moves()) == 1
    entry = _state(tmp_path)["live"][ID]
    assert entry["done"] is None and entry["scheduled"] == later.isoformat()  # waiting for its start again


def test_a_given_up_slot_the_tab_merely_writes_differently_is_looked_at_once(wired, tmp_path):  # noqa: F811
    old = _now() - timedelta(hours=13)
    state = _state(tmp_path)
    state["videos"][ID] = RECENT
    state["live"][ID] = {"scheduled": old.isoformat(), "done": "stale", "at": RECENT,
                         "listed_start": "A"}
    _write_state(tmp_path, state)
    _set_listing(_slot("A in another zone"))
    Watch.pages = {ID: {"status": "upcoming", "scheduled": old}}
    _run(wired)
    _run(wired)
    assert _state(tmp_path)["live"][ID]["done"] == "stale" and _moves() == []
    assert Watch.fetched == []  # the second run: learned how the tab writes it


def test_an_unreadable_page_is_looked_at_again_only_after_a_while_and_never_crowds_out_others(
        wired, tmp_path):  # noqa: F811
    blocked = [f"blck{n:07d}" for n in range(notifier.START_RELOOKS)]
    start = _now() + timedelta(hours=5)
    state = _state(tmp_path)
    for video_id in [*blocked, ID]:
        state["videos"][video_id] = RECENT
        state["live"][video_id] = {"scheduled": start.isoformat(), "done": None,
                                   "at": RECENT, "listed_start": "old"}
    _write_state(tmp_path, state)
    _set_listing(*[_slot("new", video_id=v) for v in blocked], _slot("new"))
    Watch.pages = {v: {"status": "blocked"} for v in blocked}
    Watch.pages[ID] = {"status": "upcoming", "scheduled": start + timedelta(hours=1)}
    _run(wired)
    assert sorted(Watch.fetched) == sorted(blocked)
    _run(wired)
    assert Watch.fetched == [ID] and len(_moves()) == 1  # the blocked ones wait: the next one gets its look
    _run(wired)
    assert Watch.fetched == []
    state = _state(tmp_path)
    for video_id in blocked:
        state["live"][video_id]["relook_failed"] = (_now() - notifier.RELOOK_AGAIN).isoformat()
    _write_state(tmp_path, state)
    _run(wired)
    assert sorted(Watch.fetched) == sorted(blocked)  # tried again after RELOOK_AGAIN


def test_a_due_move_of_a_slot_settled_meanwhile_is_dropped(wired, tmp_path):  # noqa: F811
    start = _now() + timedelta(hours=5)
    state = _state(tmp_path)
    state["videos"][ID] = RECENT
    state["live"][ID] = {"scheduled": start.isoformat(), "done": "ended", "at": RECENT,
                         "moved": {"from": (start - timedelta(hours=1)).isoformat(), "to": start.isoformat(),
                                   "at": _now().isoformat(), "title": "t", "thumb": "x"}}
    _write_state(tmp_path, state)
    _set_listing(_slot("x", hint=None))
    _run(wired)
    assert _moves() == []


def test_a_later_move_counted_the_same_after_a_send_that_went_through_is_still_sent(wired, tmp_path):  # noqa: F811
    start = (_now() + timedelta(hours=5)).replace(second=0, microsecond=0)
    _setup(wired, tmp_path, start)
    first = start + timedelta(minutes=30)
    # The first move reached Discord although the send looked failed: no move is counted yet.
    Discord.posted.append(("1", {"content": MOVED, "embeds": [
        {"url": f"https://www.youtube.com/watch?v={ID}#start-1-{_ts(first)}"}]}))
    state = _state(tmp_path)
    state["live"][ID]["moved"] = {"from": start.isoformat(), "to": (start + timedelta(hours=2)).isoformat(),
                                  "at": _now().isoformat(), "title": "t", "thumb": "x"}
    _write_state(tmp_path, state)
    _run(wired)
    assert len(_moves()) == 2 and _moves()[1]["embeds"][0]["description"] == "開始予定が2時間遅くなりました。"


def test_streams_registered_with_watch_never_get_a_move_notice(wired, tmp_path):  # noqa: F811
    start = _now() + timedelta(minutes=5)  # in their window: looked at
    state = _state(tmp_path)
    state["videos"]["collab00002"] = RECENT
    for video_id in ("collab00001", "collab00002"):
        state["live"][video_id] = {"scheduled": start.isoformat(), "done": None,
                                   "at": RECENT, "external": True,
                                   "reg": RECENT, "checked": RECENT,
                                   "listed_start": "old"}
    _write_state(tmp_path, state)
    _set_listing(_slot("new", video_id="collab00002"))  # one listed here too, one only watched
    Watch.pages = {v: {"status": "upcoming", "scheduled": start + timedelta(hours=1), "channel_id": "UCother"}
                   for v in ("collab00001", "collab00002")}
    _run(wired)
    assert sorted(Watch.fetched) == ["collab00001", "collab00002"] and _moves() == []
    assert not any("moved" in e for e in _state(tmp_path)["live"].values())



def test_changed_slots_never_push_out_a_start_check_wherever_they_are_listed(wired, tmp_path):  # noqa: F811
    window = [f"wind{n:07d}" for n in range(notifier.LIVE_CHECKS_PER_RUN + 1)]
    changed = ["chg00000001", "chg00000002"]
    soon = _now() + timedelta(minutes=5)
    state = _state(tmp_path)
    for video_id in [*window, *changed]:
        state["videos"][video_id] = RECENT
        state["live"][video_id] = {"scheduled": soon.isoformat(), "done": None, "at": RECENT, "listed_start": "old"}
    for video_id in changed:
        state["live"][video_id]["scheduled"] = (soon + timedelta(hours=5)).isoformat()
    _write_state(tmp_path, state)
    _set_listing(_slot("new", video_id=changed[0]), *[_slot("old", video_id=v) for v in window],
                 _slot("new", video_id=changed[1]))
    Watch.pages = {v: {"status": "upcoming", "scheduled": soon} for v in window}
    Watch.pages.update({v: {"status": "upcoming", "scheduled": soon + timedelta(hours=5)} for v in changed})
    _run(wired)
    assert Watch.fetched == [changed[0], *window[:notifier.LIVE_CHECKS_PER_RUN], changed[1]]


def test_a_given_up_watched_stream_listed_here_is_not_looked_at_for_its_listed_time(wired, tmp_path):  # noqa: F811
    start = _now() + timedelta(hours=5)
    state = _state(tmp_path)
    state["videos"]["collab00001"] = RECENT
    state["live"]["collab00001"] = {"scheduled": start.isoformat(), "done": "stale", "at": RECENT, "external": True,
                                    "reg": RECENT, "checked": _now().isoformat()}
    _write_state(tmp_path, state)
    _set_listing(_slot("new", video_id="collab00001"))
    Watch.pages = {"collab00001": {"status": "blocked"}}
    _run(wired)
    _run(wired)
    assert Watch.fetched == []


def test_a_given_up_slot_moved_to_a_time_already_past_is_no_news(wired, tmp_path):  # noqa: F811
    state = _state(tmp_path)
    state["videos"][ID] = RECENT
    state["live"][ID] = {"scheduled": (_now() - timedelta(days=3)).isoformat(), "done": "stale", "at": RECENT}
    _write_state(tmp_path, state)
    _set_listing(_slot("B"))
    Watch.pages = {ID: {"status": "upcoming", "scheduled": _now() - timedelta(hours=3)}}
    _run(wired)
    assert Watch.fetched == [ID] and _moves() == [] and "moved" not in _state(tmp_path)["live"][ID]


def test_a_move_left_for_one_destination_is_dropped_once_it_moved_again(wired, tmp_path):  # noqa: F811
    start = (_now() + timedelta(hours=5)).replace(second=0, microsecond=0)
    state = _state(tmp_path)
    state.setdefault("destinations", {})["own"] = {"channels": {"default": "700"}, "kinds": list(dests.DEFAULT_KINDS),
                                                   "enabled": True}
    state["destinations_updated"] = "2099-01-01T00:00:00+00:00"
    _write_state(tmp_path, state)
    _setup(wired, tmp_path, start)
    Discord.fail = {"700": 503}
    _set_listing(_slot("A"))
    Watch.pages[ID] = {"status": "upcoming", "scheduled": start + timedelta(minutes=30)}
    _run(wired)
    assert len(_moves()) == 1 and _moves("700") == []
    Discord.fail = {}
    _set_listing(_slot("B"))
    Watch.pages[ID] = {"status": "upcoming", "scheduled": start + timedelta(hours=2)}
    _run(wired)
    [move] = _moves("700")  # only the newest move: the retry of the older one is no longer true
    assert move["embeds"][0]["fields"][1]["value"].startswith(f"<t:{_ts(start + timedelta(hours=2))}:F>")


def test_a_readable_look_clears_an_earlier_failed_one(wired, tmp_path):  # noqa: F811
    soon = _now() + timedelta(minutes=5)  # in its window: looked at every run
    state = _state(tmp_path)
    state["videos"][ID] = RECENT
    state["live"][ID] = {"scheduled": soon.isoformat(), "done": None, "at": RECENT, "listed_start": "x",
                         "relook_failed": _now().isoformat()}
    _write_state(tmp_path, state)
    _set_listing(_slot("x"))
    Watch.pages = {ID: {"status": "upcoming", "scheduled": soon}}
    _run(wired)
    assert Watch.fetched == [ID] and "relook_failed" not in _state(tmp_path)["live"][ID]


"""View-count milestones: a registered video passing e.g. 2,000,000 views is announced once to every
destination taking "milestone" notices, and once a day the forecast of when it gets there goes to the
destinations taking "forecast" notices (milestones.py, milestone_cli.py, notifier.check_milestones)."""

import dataclasses
import math
import re
import time
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest

from achichi_notifier import destinations as dests
from achichi_notifier import milestone_cli, milestones, notifier, render
from achichi_notifier.config import ConfigError
from achichi_notifier.discord_api import PREVIEW_MARK, SUPPRESS_NOTIFICATIONS, is_preview
from achichi_notifier.milestones import (CLOSE_EVERY, CLOSE_LOOK, CLOSE_MIN_WAIT, CLOSE_UNTIL, FAIL_ALERT, FORECAST_HOUR, GONE_AFTER,
                                         HOUR, KEEP_POINTS, LOOKS_PER_RUN, MAX_FORECASTS, MAX_GAP, MAX_PAIR_GAP,
                                         MAX_POINTS, MIN_GAP, POINT_EVERY, RATE_SPAN, RUN_EVERY, MilestoneWatch,
                                         close, default_goal, forecast, forecast_text, merge, parse_goal,
                                         passed_goal, prune, recent_rate, record, when)
from achichi_notifier.state import FileStateStore, State
from achichi_notifier.youtube import VideoInfo, YouTubeError

from test_notifier import FakeYouTube, _state, _write_state, fake_youtube  # noqa: F401
from test_thumbnails import Discord, _add_dest, _run, wired  # noqa: F401

VID, VID2 = "IJUJV-5Im_M", "pm4Vck0LCqE"
GOAL = 2_000_000
T0 = 1_800_000_000  # 2027-01-15 08:00 UTC = 17:00 JST, on the hour
D0 = T0 + 7 * HOUR  # the next JST midnight
REG = "2026-12-17T00:00:00+00:00"
OWN, FRIEND, OLD = "700", "500", "600"
CONTENT = "🎉 200万回再生を突破しました"


def _at(ts):
    return datetime.fromtimestamp(ts, timezone.utc)


def _entry(video=VID, goal=GOAL, **extra):
    return {"video": video, "goal": goal, "reg": REG, "done": None, "at": REG, "title": f"title {video}", **extra}


class Clock:
    """The run's clock (notifier._clock / _sleep): seconds slept, plus what the run spent."""

    def __init__(self):
        self.slept, self.spent = [], 0

    def __call__(self):
        return sum(self.slept) + self.spent


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The reads near the goal (notifier.run) never sleep for real."""
    fake = Clock()
    monkeypatch.setattr(notifier, "_clock", fake)
    monkeypatch.setattr(notifier, "_sleep", fake.slept.append)
    return fake


@pytest.fixture(autouse=True)
def _no_forecast(monkeypatch):
    """The daily forecast goes out from FORECAST_HOUR JST: tests turn it on when they want it."""
    monkeypatch.setattr(milestones, "FORECAST_HOUR", 24)


# ---------------------------------------------------------------------- numbers


@pytest.mark.parametrize("text, value", [
    ("200万", 2_000_000), ("200万回", 2_000_000), ("２００万", 2_000_000), ("2,000,000", 2_000_000),
    ("2000000", 2_000_000), ("1.5億", 150_000_000), ("200万回再生", 2_000_000), (" 3万 ", 30_000),
    ("1.5万", 15_000)])
def test_parse_goal(text, value):
    assert parse_goal(text) == value


@pytest.mark.parametrize("text", ["", "abc", "0", "1.5", "-5", "万", "200万x", "1e6", "0.00001万"])
def test_parse_goal_rejects_what_is_no_whole_number_of_views(text):
    with pytest.raises(ValueError):
        parse_goal(text)


@pytest.mark.parametrize("views, goal, passed", [
    (1_915_777, 2_000_000, 1_000_000), (1_861_280, 2_000_000, 1_000_000), (999, 1_000, 900),
    (85_000, 90_000, 80_000), (2_000_000, 3_000_000, 2_000_000), (5, 10, None), (0, 10, None)])
def test_the_default_goal_is_the_next_round_number(views, goal, passed):
    assert default_goal(views) == goal and passed_goal(views) == passed


def test_format_count_uses_japanese_units_for_round_numbers():
    assert [render.format_count(n) for n in (2_000_000, 150_000_000, 100_000_000, 10_000, 1_915_777, 0)] == [
        "200万", "1億5000万", "1億", "1万", "1,915,777", "0"]


def test_when_is_jst_with_the_weekday():
    assert when(datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)) == "12/29（火）21時ごろ"


# ---------------------------------------------------------------------- readings and forecast


def test_record_keeps_about_one_reading_an_hour_for_two_weeks():
    entry = {}
    runs = 15 * 24 * 12  # every 5 minutes for 15 days
    for i in range(runs):
        record(entry, T0 + i * 300, 1000 + i)
    points = entry["points"]
    assert entry["last"] == [T0 + (runs - 1) * 300, 1000 + runs - 1]
    assert {b[0] - a[0] for a, b in zip(points, points[1:])} == {POINT_EVERY}
    assert points[0][0] >= entry["last"][0] - KEEP_POINTS and len(points) <= MAX_POINTS


def _hourly(entry, start, hours, views, pace):
    """Hourly readings from `start`: pace(jst_hour) views in each hour."""
    for k in range(hours + 1):
        record(entry, start + k * HOUR, views)
        views += pace((start + k * HOUR) // HOUR % 24 + 9)
    return entry


def test_no_forecast_before_three_hours_of_readings():
    entry = _hourly(_entry(), T0, 2, 1_990_000, lambda h: 1000)
    assert forecast(entry, _at(T0 + 2 * HOUR)) is None
    assert "まだ" in forecast_text(entry, _at(T0 + 2 * HOUR))


def test_less_than_a_day_of_readings_goes_by_the_average_pace():
    entry = _hourly(_entry(), T0, 6, 1_980_000, lambda h: 1000)  # last: 1,986,000 at T0+6h
    fc = forecast(entry, _at(T0 + 6 * HOUR))
    assert fc.linear and fc.early is None and fc.late is None
    assert abs(fc.eta.timestamp() - (T0 + 20 * HOUR)) < 1  # 14,000 more at 1,000 an hour
    assert round(fc.per_day) == 24_000 and fc.views == 1_986_000
    text = forecast_text(entry, _at(T0 + 6 * HOUR))
    assert when(fc.eta) in text and "平均のペース" in text and "24,000" in text


def _evening_heavy(h):
    return 3000 if h % 24 >= 20 else 500  # 20-24 JST: 3,000 an hour; else 500 (22,000 a day)


def test_days_of_readings_follow_the_hour_of_day_pattern():
    entry = _hourly(_entry(), D0, 72, 1_000_000, _evening_heavy)
    last_views = entry["last"][1]
    entry["goal"] = last_views + 20 * 500 + 2 * 3000  # 20 quiet hours, then 2 busy ones
    fc = forecast(entry, _at(D0 + 72 * HOUR))
    assert not fc.linear
    assert abs(fc.eta.timestamp() - (D0 + 72 * HOUR + 22 * HOUR)) < 1  # 22:00 JST, not the average's ~17:27
    assert fc.early == fc.eta == fc.late  # every day went at the same pace
    assert round(fc.per_day) == 22_000


def test_the_range_comes_from_the_fastest_and_the_slowest_recent_day():
    entry = _hourly(_entry(), D0, 24, 1_000_000, _evening_heavy)
    _hourly(entry, D0 + 24 * HOUR, 24, entry["last"][1], lambda h: 2 * _evening_heavy(h))
    _hourly(entry, D0 + 48 * HOUR, 24, entry["last"][1], _evening_heavy)
    entry["goal"] = entry["last"][1] + 50_000
    fc = forecast(entry, _at(D0 + 72 * HOUR))
    assert fc.early < fc.eta < fc.late


def test_no_forecast_without_growth_nor_over_gaps_too_long():
    flat = _hourly(_entry(), T0, 6, 1_990_000, lambda h: 0)
    assert forecast(flat, _at(T0 + 6 * HOUR)) is None and "出せません" in forecast_text(flat, _at(T0 + 6 * HOUR))
    far_apart = _entry(points=[[T0, 1_990_000]], last=[T0 + 10 * HOUR, 1_995_000])
    assert forecast(far_apart, _at(T0 + 10 * HOUR)) is None  # nothing known of the hours between
    slow = _hourly(_entry(goal=10 ** 9), T0, 6, 1_000_000, lambda h: 1)
    assert forecast(slow, _at(T0 + 6 * HOUR)) is None  # more than a year away


def test_a_count_youtube_lowered_never_counts_as_negative_growth():
    entry = _entry(points=[[T0, 1_990_000], [T0 + HOUR, 1_989_000], [T0 + 2 * HOUR, 1_990_000],
                           [T0 + 3 * HOUR, 1_991_000]])
    fc = forecast(entry, _at(T0 + 3 * HOUR))
    assert fc is not None and fc.per_day > 0 and fc.eta > _at(T0 + 3 * HOUR)


# ---------------------------------------------------------------------- merge and prune


def test_merge_announced_always_wins():
    announced = _entry(done="announced", hit=[T0, GOAL], reg=REG)
    newer = _entry(reg="2027-01-01T00:00:00+00:00", last=[T0 + HOUR, GOAL + 5])
    assert merge(newer, announced)["done"] == "announced"
    assert merge(announced, newer)["done"] == "announced"


def test_merge_a_newer_registration_or_removal_wins():
    removed = _entry(done="removed", reg="2027-01-02T00:00:00+00:00")
    assert merge(_entry(), removed)["done"] == "removed"
    again = _entry(reg="2027-01-03T00:00:00+00:00")
    assert merge(removed, again)["done"] is None


def test_merge_keeps_the_earliest_hit_of_one_registration_and_every_reading():
    mine = _entry(points=[[T0, 1_999_000]], last=[T0 + HOUR, 2_000_100], hit=[T0 + HOUR, 2_000_100], fc="2027-01-15")
    theirs = _entry(points=[[T0 - HOUR, 1_998_000]], last=[T0 + 30 * 60, 2_000_010], hit=[T0 + 30 * 60, 2_000_010],
                    fc="2027-01-14", next="2027-01-15T09:00:00+00:00")
    merged = merge(mine, theirs)
    assert merged["hit"] == [T0 + 30 * 60, 2_000_010]
    assert merged["last"] == [T0 + HOUR, 2_000_100]
    assert [p[0] for p in merged["points"]] == [T0 - HOUR, T0]
    assert merged["fc"] == "2027-01-15" and merged["next"] == "2027-01-15T09:00:00+00:00"
    other_reg = dict(theirs, reg="2027-01-01T00:00:00+00:00", hit=None)
    assert "hit" in merge(other_reg, mine) and merge(other_reg, mine)["hit"] is None  # never another registration's


def test_merge_the_reached_copy_wins_over_the_waiting_one():
    assert merge(_entry(), _entry(hit=[T0, GOAL]))["hit"] == [T0, GOAL]
    assert merge(_entry(hit=[T0, GOAL]), _entry())["hit"] == [T0, GOAL]


def test_prune_keeps_waiting_entries_whatever_their_age():
    now = _at(T0)
    entries = {
        "old-waiting": _entry(at="2020-01-01T00:00:00+00:00"),
        "old-settled": _entry(done="announced", at=(now - timedelta(days=400)).isoformat()),
        "recent-settled": _entry(done="announced", at=(now - timedelta(days=10)).isoformat()),
    }
    assert set(prune(entries, now)) == {"old-waiting", "recent-settled"}
    many = {f"s{i}": _entry(done="removed", at=(now - timedelta(minutes=i)).isoformat()) for i in range(300)}
    kept = prune({**many, "w": _entry(at="2020-01-01T00:00:00+00:00")}, now)
    assert len(kept) == milestones.MAX_ENTRIES and "w" in kept and "s0" in kept and "s299" not in kept


def test_state_keeps_and_merges_milestones():
    data = {"milestones": {f"{VID}@{GOAL}": _entry(hit=[T0, GOAL])}}
    state = State.from_dict(data)
    assert "milestones" not in state.extra and state.to_dict()["milestones"] == data["milestones"]
    older = State.from_dict({"milestones": {f"{VID}@{GOAL}": _entry()}})
    announced = State.from_dict({"milestones": {f"{VID}@{GOAL}": _entry(done="announced")}})
    older.merge_from(announced)
    assert older.milestones[f"{VID}@{GOAL}"]["done"] == "announced"


# ---------------------------------------------------------------------- MilestoneWatch


class YT:
    """Stands in for YouTubeClient: API counts and watch pages."""

    def __init__(self, counts=None, api=True, pages=None, fail=None):
        self.api_key = "key" if api else None
        self.counts = counts or {}
        self.pages = pages or {}  # video id -> {views, gone, readable, kind, title}
        self.fail = fail
        self.api_calls, self.page_calls = [], []

    def fetch_view_counts(self, ids):
        self.api_calls.append(list(ids))
        if self.fail:
            raise YouTubeError(self.fail)
        return {i: self.counts[i] for i in ids if i in self.counts}

    def fetch_video_info(self, ref):
        self.page_calls.append(ref.video_id)
        page = self.pages.get(ref.video_id, {})
        return VideoInfo(video_id=ref.video_id, kind=page.get("kind", "video"),
                         title=page.get("title", f"new title {ref.video_id}"), url="u",
                         thumbnail=f"https://i.ytimg.com/vi/{ref.video_id}/maxresdefault.jpg",
                         from_watch_page=page.get("readable", True), gone=page.get("gone", False),
                         views=page.get("views"), published=datetime(2026, 9, 26, 12, tzinfo=timezone.utc))


def test_one_api_call_reads_every_waiting_video():
    state = State()
    state.milestones = {f"{VID}@{GOAL}": _entry(), f"{VID}@3000000": _entry(goal=3_000_000),
                        f"{VID2}@{GOAL}": _entry(VID2), "x@5": _entry("x" * 11, goal=5, done="removed")}
    yt = YT(counts={VID: 1_915_777, VID2: 1_861_280})
    assert MilestoneWatch(yt, _at(T0)).run(state, None) == []
    assert yt.api_calls == [[VID, VID2]] and yt.page_calls == []
    assert state.milestones[f"{VID}@{GOAL}"]["last"] == [T0, 1_915_777]
    assert state.milestones[f"{VID}@3000000"]["last"] == [T0, 1_915_777]
    assert "last" not in state.milestones["x@5"]


def test_reaching_the_goal_gives_one_notice_with_a_fresh_title_until_it_is_settled():
    state = State()
    state.milestones = {f"{VID}@{GOAL}": _entry(thumb="old.jpg")}
    yt = YT(counts={VID: 2_000_123})
    [notice] = MilestoneWatch(yt, _at(T0)).run(state, None)
    entry = state.milestones[f"{VID}@{GOAL}"]
    assert entry["hit"] == [T0, 2_000_123] and yt.page_calls == [VID]  # the title as it is now
    assert notice.key == f"{VID}@{GOAL}" and notice.sort_key == _at(T0)
    payload = notice.payload
    assert payload["content"] == CONTENT and payload["allowed_mentions"] == {"parse": []}
    [embed] = payload["embeds"]
    assert embed["url"] == f"https://www.youtube.com/watch?v={VID}#views-{GOAL}"
    assert embed["title"] == f"new title {VID}" and embed["image"]["url"].endswith("maxresdefault.jpg")
    assert embed["fields"][0]["value"] == "2,000,123 回"
    assert embed["fields"][1]["value"].startswith("111 日（2026/09/26 公開）")
    assert embed["timestamp"] == _at(T0).isoformat()
    yt2 = YT(counts={VID: 2_000_500})
    [again] = MilestoneWatch(yt2, _at(T0 + 300)).run(state, None)
    assert yt2.api_calls == [] and yt2.page_calls == [] and again.payload == payload  # not read again
    milestones.settle(entry, "announced", "x")
    assert MilestoneWatch(YT(counts={VID: 2_000_600}), _at(T0 + 600)).run(state, None) == []


def test_exactly_the_goal_counts_as_reached():
    state = State()
    state.milestones = {f"{VID}@{GOAL}": _entry()}
    [notice] = MilestoneWatch(YT(counts={VID: GOAL}), _at(T0)).run(state, None)
    assert notice.payload["embeds"][0]["fields"][0]["value"] == "2,000,000 回"


def test_without_the_api_the_watch_pages_are_read_by_their_schedule():
    state = State()
    state.milestones = {f"v{i}@{GOAL}": _entry(f"v{i:010d}") for i in range(3)}
    yt = YT(fail="videos.list -> HTTP 403 (quotaExceeded)",
            pages={f"v{i:010d}": {"views": 1_900_000 + i} for i in range(3)})
    watch = MilestoneWatch(yt, _at(T0))
    watch.run(state, None)
    assert "videos.list -> HTTP 403 (quotaExceeded)" in watch.problem and "視聴ページで読んでいます" in watch.problem
    assert len(yt.page_calls) == LOOKS_PER_RUN
    looked = [e for e in state.milestones.values() if e["video"] in yt.page_calls]
    assert all(e["last"][0] == T0 and e["next"] == (_at(T0) + MAX_GAP).isoformat() for e in looked)
    yt.page_calls = []
    MilestoneWatch(yt, _at(T0 + 300)).run(state, None)
    assert len(yt.page_calls) == 1  # the third (never looked at); the others are not due yet
    yt.page_calls = []
    MilestoneWatch(yt, _at(T0 + 3600)).run(state, None)
    assert len(yt.page_calls) == LOOKS_PER_RUN  # due again an hour on


def test_close_to_the_goal_the_watch_page_is_looked_at_sooner():
    entry = _hourly(_entry(), T0, 6, 1_999_000 - 6000 * 4, lambda h: 4000)  # 1,999,000 at T0+6h; 4,000 an hour
    state = State()
    state.milestones = {f"{VID}@{GOAL}": entry}
    now = T0 + 6 * HOUR
    MilestoneWatch(YT(api=False, pages={VID: {"views": 1_999_000}}), _at(now)).run(state, None)
    assert entry["next"] == (_at(now) + timedelta(minutes=7.5)).isoformat()  # half of the 15 minutes left
    far = _entry(VID2)
    state.milestones[f"{VID2}@{GOAL}"] = far
    MilestoneWatch(YT(api=False, pages={VID2: {"views": 1_000_000}}), _at(now)).run(state, None)
    assert far["next"] == (_at(now) + MAX_GAP).isoformat()
    assert MIN_GAP <= timedelta(minutes=7.5) <= MAX_GAP


def test_a_video_gone_for_a_day_settles_and_an_unreadable_page_is_no_reading():
    state = State()
    state.milestones = {f"{VID}@{GOAL}": _entry(), f"{VID2}@{GOAL}": _entry(VID2)}
    yt = YT(counts={}, pages={VID: {"gone": True}, VID2: {"readable": False}})  # the API lists neither
    watch = MilestoneWatch(yt, _at(T0))
    watch.run(state, None)
    gone = state.milestones[f"{VID}@{GOAL}"]
    assert not gone.get("done") and gone["gone_since"] == _at(T0).isoformat()  # maybe private for a while
    assert watch.problem is None
    MilestoneWatch(yt, _at(T0 + 2 * HOUR)).run(state, None)
    assert not gone.get("done")  # gone for 2 hours only
    later = MilestoneWatch(yt, _at(T0) + GONE_AFTER)
    later.run(state, None)
    assert gone["done"] == "gone" and gone["unreported"]
    keys, report = MilestoneWatch.gone_reports(state)
    assert keys == [f"{VID}@{GOAL}"] and "通知しませんでした" in report and f"title {VID}" in report
    unreadable = state.milestones[f"{VID2}@{GOAL}"]
    assert not unreadable.get("done") and "last" not in unreadable and unreadable["fails"] == 3


def test_a_gone_page_followed_by_a_readable_one_starts_over():
    state = State()
    state.milestones = {f"{VID}@{GOAL}": _entry()}
    MilestoneWatch(YT(api=False, pages={VID: {"gone": True}}), _at(T0)).run(state, None)
    MilestoneWatch(YT(api=True, counts={VID: 1_916_000}), _at(T0 + 3600)).run(state, None)
    entry = state.milestones[f"{VID}@{GOAL}"]
    assert "gone_since" not in entry and not entry.get("done")
    MilestoneWatch(YT(api=False, pages={VID: {"gone": True}}), _at(T0) + GONE_AFTER).run(state, None)
    assert not entry.get("done")  # gone again just now, not for a day


def test_watch_pages_failing_in_a_row_are_reported():
    state = State()
    state.milestones = {f"{VID}@{GOAL}": _entry(fails=FAIL_ALERT - 1)}
    watch = MilestoneWatch(YT(api=False, pages={VID: {"readable": False}}), _at(T0))
    watch.run(state, None)
    assert f"title {VID}" in watch.problem


@pytest.mark.parametrize("kind", ["live_now", "live_upcoming", "premiere"])
def test_a_stream_on_air_or_a_premiere_gives_no_reading(kind):
    state = State()
    state.milestones = {f"{VID}@{GOAL}": _entry()}
    MilestoneWatch(YT(api=False, pages={VID: {"views": 5_000_000, "kind": kind}}), _at(T0)).run(state, None)
    assert "hit" not in state.milestones[f"{VID}@{GOAL}"]


def test_the_daily_forecast_goes_once_from_its_hour(monkeypatch):
    monkeypatch.setattr(milestones, "FORECAST_HOUR", FORECAST_HOUR)
    state = State()
    state.milestones = {f"{VID}@{GOAL}": _hourly(_entry(thumb="t.jpg"), D0 - 9 * HOUR, 6, 1_990_000, lambda h: 1000),
                        f"{VID2}@{GOAL}": _entry(VID2, last=[T0, 1_861_280]),
                        "reached@1": _entry("r" * 11, hit=[T0, 5])}
    before = _at(D0 - 4 * HOUR)  # 20:00 JST
    assert MilestoneWatch(YT(), before).forecast_notice(state, None) is None
    at_nine = _at(D0 - 3 * HOUR)  # 21:00 JST
    notice = MilestoneWatch(YT(), at_nine).forecast_notice(state, None)
    payload = notice.payload
    assert notice.key == "forecast@2027-01-15" and payload["flags"] == SUPPRESS_NOTIFICATIONS
    assert payload["content"] == render.HEADLINES["milestone_forecast"]
    [first] = payload["embeds"]  # VID2 has no forecast yet; the reached one is left out
    assert first["title"] == f"title {VID}" and first["url"].endswith(f"#forecast-{GOAL}-20270115")
    assert "あと 4,000 回（いま 1,996,000 回）" in first["description"] and "予想 **01/16（土）1時ごろ**" in first["description"]
    assert first["thumbnail"] == {"url": "t.jpg"}
    state.milestones[f"{VID}@{GOAL}"]["fc"] = "2027-01-15"  # what _mark_handled does (to the waiting ones)
    state.milestones["new@1"] = _hourly(_entry("n" * 11, goal=10 ** 7), T0 - 6 * HOUR, 6, 1, lambda h: 1000)
    assert MilestoneWatch(YT(), at_nine + timedelta(hours=1)).forecast_notice(state, None) is None  # tomorrow
    assert MilestoneWatch(YT(), at_nine + timedelta(days=1)).forecast_notice(state, None) is not None


def test_no_forecast_message_when_no_entry_has_a_forecast(monkeypatch):
    monkeypatch.setattr(milestones, "FORECAST_HOUR", FORECAST_HOUR)
    state = State()
    state.milestones = {f"{VID}@{GOAL}": _entry(last=[T0, 1_861_280])}
    assert MilestoneWatch(YT(), _at(D0 - 3 * HOUR)).forecast_notice(state, None) is None


def test_the_forecast_message_shows_the_ten_nearest_their_goal(monkeypatch):
    monkeypatch.setattr(milestones, "FORECAST_HOUR", FORECAST_HOUR)
    state = State()
    for i in range(MAX_FORECASTS + 2):
        state.milestones[f"v{i}@{GOAL}"] = _hourly(_entry(f"v{i:010d}"), T0 - 6 * HOUR, 6, 1_900_000 + i * 1000,
                                                    lambda h: 100)
    payload = MilestoneWatch(YT(), _at(D0 - 3 * HOUR)).forecast_notice(state, None).payload
    assert [e["title"] for e in payload["embeds"]] == [f"title v{i:010d}" for i in range(11, 1, -1)]


# ---------------------------------------------------------------------- the run


@pytest.fixture
def api(monkeypatch):
    """The fake YouTube client gets an API key and these counts."""
    counts: dict = {}

    def fetch_view_counts(self, ids):
        return {i: counts[i] for i in ids if i in counts}

    monkeypatch.setattr(FakeYouTube, "api_key", "key", raising=False)
    monkeypatch.setattr(FakeYouTube, "fetch_view_counts", fetch_view_counts, raising=False)
    return counts


def _register(tmp_path, *videos, goal=GOAL):
    state = _state(tmp_path)
    for video in videos:
        state.setdefault("milestones", {})[f"{video}@{goal}"] = _entry(video, goal)
    _write_state(tmp_path, state)


def _milestone_posts(channel=None):
    return [c for c, p, _ in Discord.posted if p["content"].startswith("🎉") and (channel is None or c == channel)]


def _destinations(tmp_path):
    _add_dest(tmp_path, "own", OWN, [*dests.DEFAULT_KINDS, "forecast"])
    _add_dest(tmp_path, "friend", FRIEND, list(dests.DEFAULT_KINDS))
    _add_dest(tmp_path, "old", OLD, [k for k in dests.DEFAULT_KINDS if k != "milestone"])


def test_a_reached_goal_goes_once_to_every_destination_taking_milestones(wired, tmp_path, api):  # noqa: F811
    _destinations(tmp_path)
    _register(tmp_path, VID)
    api[VID] = 1_999_999
    _run(wired)
    assert _milestone_posts() == []
    api[VID] = 2_000_001
    _run(wired)
    assert sorted(_milestone_posts()) == sorted(["1", OWN, FRIEND])  # main, and never "old"
    entry = _state(tmp_path)["milestones"][f"{VID}@{GOAL}"]
    assert entry["done"] == "announced" and entry["hit"][1] == 2_000_001 and entry["points"]  # for a next goal
    api[VID] = 2_000_100
    _run(wired)
    assert len(_milestone_posts()) == 3  # never twice


def test_a_notice_that_reached_nobody_is_tried_again(wired, tmp_path, api):  # noqa: F811
    _destinations(tmp_path)
    _register(tmp_path, VID)
    api[VID] = 2_000_001
    Discord.fail = {"1": 503, OWN: 503, FRIEND: 503}
    _run(wired)
    assert _milestone_posts() == [] and not _state(tmp_path)["milestones"][f"{VID}@{GOAL}"].get("done")
    Discord.fail = {}
    _run(wired)
    assert sorted(_milestone_posts()) == sorted(["1", OWN, FRIEND])


def test_a_reached_goal_no_destination_takes_is_held_until_one_does(wired, tmp_path, api):  # noqa: F811
    cfg = dataclasses.replace(wired, channel_ids={})  # no main destination (main takes milestones)
    state = State()
    state.destinations["old"] = {"channels": {"default": OLD},
                                 "kinds": [k for k in dests.DEFAULT_KINDS if k != "milestone"]}
    state.milestones = {f"{VID}@{GOAL}": _entry()}
    api[VID] = 2_000_001
    result = notifier.CollectResult()
    notifier.Notifier(cfg, FakeYouTube()).check_milestones(state, result)
    assert result.notifications == []
    entry = state.milestones[f"{VID}@{GOAL}"]
    assert entry["hit"][1] == 2_000_001 and not entry.get("done")  # held, not settled
    state.destinations["own"] = {"channels": {"default": OWN}, "kinds": ["milestone"]}
    notifier.Notifier(cfg, FakeYouTube()).check_milestones(state, result)
    [note] = result.notifications
    assert (note.kind, note.item_type, note.item_id) == ("milestone", "milestone", f"{VID}@{GOAL}")


def _with_history(tmp_path, video, views_now):
    """A registered video read every hour for the last 6 hours (on the real clock)."""
    now = int(time.time())
    state = _state(tmp_path)
    entry = _hourly(_entry(video), now - 6 * HOUR - 60, 6, views_now - 6000, lambda h: 1000)
    state.setdefault("milestones", {})[f"{video}@{GOAL}"] = entry
    _write_state(tmp_path, state)


def _forecasts():
    return [(c, p) for c, p, _ in Discord.posted if p["content"] == render.HEADLINES["milestone_forecast"]]


def test_the_forecast_goes_only_where_forecast_is_listed_and_silently(wired, tmp_path, api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(milestones, "FORECAST_HOUR", 0)
    monkeypatch.setattr(Discord, "recent_notices", lambda self, channel_id, limit=50: [])  # only the state counts
    _destinations(tmp_path)
    _with_history(tmp_path, VID, 1_915_777)
    api[VID] = 1_915_777
    _run(wired)
    [(channel, payload)] = _forecasts()
    assert channel == OWN and payload["flags"] == SUPPRESS_NOTIFICATIONS and not is_preview(payload)
    today = datetime.now(milestones.JST).date().isoformat()
    assert _state(tmp_path)["milestones"][f"{VID}@{GOAL}"]["fc"] == today
    _run(wired)
    assert len(_forecasts()) == 1  # once a day


def test_a_failing_milestone_check_never_stops_the_other_notifications(wired, tmp_path, api, monkeypatch):  # noqa: F811
    _register(tmp_path, VID)
    def boom(self, state, meta):
        raise RuntimeError("bad entry")
    monkeypatch.setattr(MilestoneWatch, "run", boom)
    FakeYouTube.videos = [_ref_new(), *FakeYouTube.videos]
    assert _run(wired) == 0
    assert [p["embeds"][0]["url"] for _, p, _ in Discord.posted] == ["https://www.youtube.com/watch?v=new00000001"]
    runner = _state(tmp_path)["runners"]["primary"]
    assert runner["milestone_problem_streak"] == 1


def _ref_new():
    from achichi_notifier.youtube import VideoRef
    return VideoRef("new00000001", {"videos", "rss"}, title="new")


def test_repeated_api_failures_reach_the_admin_channel_once(wired, tmp_path, monkeypatch):  # noqa: F811
    def fail(self, ids):
        raise YouTubeError("videos.list -> HTTP 403 (accessNotConfigured)")
    monkeypatch.setattr(FakeYouTube, "api_key", "key", raising=False)
    monkeypatch.setattr(FakeYouTube, "fetch_view_counts", fail, raising=False)
    _register(tmp_path, VID)
    for _ in range(notifier.THUMB_ALERT_STREAK + 1):
        _run(wired)
    alerts = [p["content"] for c, p, _ in Discord.posted if c == "999"]
    assert len(alerts) == 1 and alerts[0].startswith("⚠️ **再生回数の節目の確認で問題が起きています**")
    assert "accessNotConfigured" in alerts[0] and "key" not in alerts[0].split("**")[2][:5]


def test_milestone_is_an_ordinary_kind_and_forecast_a_trial_one():
    assert "milestone" in dests.DEFAULT_KINDS and "milestone" in dests.MAIN_KINDS
    assert "forecast" not in dests.DEFAULT_KINDS and "forecast" not in dests.MAIN_KINDS
    assert dests.Destination(name="main", channels={"default": "1"}).wants("milestone")
    assert not dests.Destination(name="main", channels={"default": "1"}).wants("milestone_forecast")
    assert dests.kind_key("milestone_forecast") == "forecast" and render.GROUPS["milestone"] == "video"
    assert {"milestone", "forecast"} <= set(dests.MENTION_KINDS)


# ---------------------------------------------------------------------- the CLI


@pytest.fixture
def cli(wired, tmp_path, monkeypatch):  # noqa: F811
    store = FileStateStore(tmp_path / "state.json")
    yt = YT(counts={VID: 1_915_777, VID2: 1_861_280},
            pages={VID: {"views": 1_915_000, "title": "私は、わたしの事が好き。"}, VID2: {"views": 1_861_000},
                   "livelive001": {"views": 10, "kind": "live_now"}, "unreadable1": {"readable": False},
                   "deleted0001": {"gone": True}, "passed00001": {"views": 3_000_000}})
    monkeypatch.setattr(milestone_cli, "_client", lambda cfg: None)
    monkeypatch.setattr(milestone_cli, "_store", lambda cfg, discord: store)
    monkeypatch.setattr(milestone_cli, "YouTubeClient", lambda channel_id, api_key=None: yt)
    return dataclasses.replace(wired, youtube_api_key="key"), yt


def test_cli_registers_with_the_next_round_number(cli, tmp_path, capsys):
    cfg, yt = cli
    assert milestone_cli.cmd_add(cfg, [f"https://www.youtube.com/watch?v={VID}", VID2], None) == 0
    out = capsys.readouterr().out
    assert "✅ 登録しました: 私は、わたしの事が好き。" in out and "あと 84,223 回" in out and "送り先: main" in out
    entries = _state(tmp_path)["milestones"]
    assert set(entries) == {f"{VID}@{GOAL}", f"{VID2}@{GOAL}"}
    entry = entries[f"{VID}@{GOAL}"]
    assert entry["last"][1] == 1_915_777 and not entry["done"] and entry["reg"]  # the API's count
    assert milestone_cli.cmd_add(cfg, [VID], "200万") == 0
    assert "もう登録してあります" in capsys.readouterr().out
    assert milestone_cli.cmd_add(cfg, [VID], "3,000,000") == 0
    entries = _state(tmp_path)["milestones"]
    assert entries[f"{VID}@3000000"]["points"] == entries[f"{VID}@{GOAL}"]["points"]  # the readings carry over


@pytest.mark.parametrize("video, message", [
    ("livelive001", "配信中"), ("unreadable1", "視聴ページを読めません"), ("deleted0001", "見つかりません"),
    ("passed00001", "もう 200万回を超えています（いま 3,000,000 回）")])
def test_cli_refuses_what_it_cannot_watch(cli, tmp_path, capsys, video, message):
    cfg, yt = cli
    yt.api_key = None
    assert milestone_cli.cmd_add(cfg, [video], "200万" if video == "passed00001" else None) == 1
    assert message in capsys.readouterr().out
    assert not _state(tmp_path).get("milestones")


def test_cli_refuses_a_goal_already_announced_and_bad_counts(cli, tmp_path, capsys):
    cfg, _ = cli
    _register(tmp_path, VID)
    state = _state(tmp_path)
    state["milestones"][f"{VID}@{GOAL}"]["done"] = "announced"
    _write_state(tmp_path, state)
    assert milestone_cli.cmd_add(cfg, [VID], "200万") == 0
    assert "もう通知済み" in capsys.readouterr().out
    with pytest.raises(ConfigError):
        milestone_cli.cmd_add(cfg, [VID], "たくさん")


def test_cli_list_and_remove(cli, tmp_path, capsys):
    cfg, _ = cli
    assert milestone_cli.cmd_add(cfg, [VID], None) == 0
    capsys.readouterr()
    assert milestone_cli.cmd_list(cfg) == 0
    out = capsys.readouterr().out
    assert f"{VID}  200万回  待機中" in out and "いま 1,915,777 回" in out and "予想はまだ出せません" in out
    assert milestone_cli.cmd_remove(cfg, VID, None) == 0
    assert _state(tmp_path)["milestones"][f"{VID}@{GOAL}"]["done"] == "removed"
    assert milestone_cli.cmd_remove(cfg, VID, None) == 1  # nothing waiting any more
    assert milestone_cli.cmd_add(cfg, [VID], None) == 0  # registering again starts over
    assert not _state(tmp_path)["milestones"][f"{VID}@{GOAL}"]["done"]


# ---------------------------------------------------------------------- what the review asked to pin


def test_recent_days_weigh_more_in_the_pace():
    entry = _hourly(_entry(), D0, 48, 1_000_000, lambda h: 500)  # two days at 500 an hour...
    _hourly(entry, D0 + 48 * HOUR, 24, entry["last"][1], lambda h: 1500)  # ...then a day at 1,500
    entry["goal"] = entry["last"][1] + 30_000
    hours = (forecast(entry, _at(D0 + 72 * HOUR)).eta.timestamp() - (D0 + 72 * HOUR)) / HOUR
    assert 20 < hours < 33  # the plain average (833 an hour) would say 36


def test_the_range_leaves_out_today_and_days_read_only_in_part():
    entry = _hourly(_entry(), D0, 48, 1_000_000, lambda h: 1000)
    _hourly(entry, D0 + 48 * HOUR, 21, entry["last"][1], lambda h: 200)  # today, slow, until 21:00 JST
    entry["goal"] = entry["last"][1] + 50_000
    fc = forecast(entry, _at(D0 + 69 * HOUR))
    assert fc.late == fc.eta  # today (21 hours read, not over yet) never counts as the slowest day
    first = _hourly(_entry(), T0, 7, 1_000_000, lambda h: 5000)  # 17:00-24:00 JST of the first day, fast
    _hourly(first, D0, 48, first["last"][1], lambda h: 1000)
    first["goal"] = first["last"][1] + 50_000
    fc = forecast(first, _at(D0 + 48 * HOUR))
    assert fc.early == fc.eta  # a day read for 7 hours never counts as the fastest


def test_a_dip_counts_as_no_growth_exactly():
    entry = _entry(points=[[T0, 1_990_000], [T0 + HOUR, 1_989_000], [T0 + 2 * HOUR, 1_990_000],
                           [T0 + 3 * HOUR, 1_991_000]])
    hours = (forecast(entry, _at(T0 + 3 * HOUR)).eta.timestamp() - (T0 + 3 * HOUR)) / HOUR
    assert abs(hours - 13.40) < 0.05  # 9,000 at ~672 an hour (0, 1,000, 1,000; recent ones weigh more)


def test_recent_pace_is_the_last_day():
    entry = _hourly(_entry(), D0, 48, 1_000_000, lambda h: 1000)
    _hourly(entry, D0 + 48 * HOUR, 24, entry["last"][1], lambda h: 500)
    entry["goal"] = entry["last"][1] + 50_000
    assert round(forecast(entry, _at(D0 + 72 * HOUR)).per_day) == 12_000


def test_a_lone_old_reading_does_not_count_as_hours_of_readings():
    # The reading kept from an earlier goal two days ago, then 5 minutes of new ones
    entry = _entry(goal=3_000_000, points=[[T0 - 2 * 24 * HOUR, 2_000_050], [T0, 2_040_000]],
                   last=[T0 + 300, 2_040_100])
    assert forecast(entry, _at(T0 + 300)) is None
    assert "まだ" in forecast_text(entry, _at(T0 + 300))


def test_an_old_reading_is_said_to_be_old():
    entry = _hourly(_entry(), T0, 6, 1_980_000, lambda h: 1000)  # read until T0+6h, 14 hours to go
    text = forecast_text(entry, _at(T0 + 10 * HOUR))
    assert "予想 **" in text and f"最後に再生回数を読めたのは {milestones.stamp(_at(T0 + 6 * HOUR))}" in text
    past = forecast_text(entry, _at(T0 + 30 * HOUR))
    assert "過ぎましたが、まだ届いたのを確かめられていません" in past and "予想 **" not in past


def test_merge_keeps_the_newest_stamps_whichever_copy_wins():
    merged = merge(_entry(fc="2027-01-14", next="2027-01-15T01:00:00+00:00"),
                   _entry(fc="2027-01-15", next="2027-01-15T02:00:00+00:00"))
    assert merged["fc"] == "2027-01-15" and merged["next"] == "2027-01-15T02:00:00+00:00"


def test_days_since_publication_are_counted_in_jst():
    payload = render.milestone_payload(VID, "t", GOAL, GOAL, _at(T0), None,
                                       datetime(2026, 9, 25, 23, tzinfo=timezone.utc), None)  # 09/26 08:00 JST
    assert payload["embeds"][0]["fields"][1]["value"].startswith("111 日（2026/09/26 公開）")
    assert payload["embeds"][0]["image"]["url"] == f"https://i.ytimg.com/vi/{VID}/hqdefault.jpg"


def test_another_channel_s_video_shows_its_own_channel():
    entry = _entry(hit=[T0, GOAL], channel="Other Ch.", channel_id="UCother")
    meta = milestones.ChannelMeta("Mela Ch.", None, "https://www.youtube.com/@AchichiMela")
    assert MilestoneWatch.payload(entry, meta, "UCmela")["embeds"][0]["author"] == {"name": "Other Ch."}
    own = dict(entry, channel_id="UCmela")
    assert MilestoneWatch.payload(own, meta, "UCmela")["embeds"][0]["author"]["name"] == "Mela Ch."


def test_a_silent_forecast_is_a_real_notice_but_other_silent_messages_are_previews():
    headline = render.HEADLINES["milestone_forecast"]
    assert not is_preview({"content": headline, "flags": SUPPRESS_NOTIFICATIONS})
    assert not is_preview({"content": f"<@&1> {headline}", "flags": SUPPRESS_NOTIFICATIONS})
    assert is_preview({"content": headline + PREVIEW_MARK, "flags": SUPPRESS_NOTIFICATIONS})
    assert is_preview({"content": render.HEADLINES["video"], "flags": SUPPRESS_NOTIFICATIONS})


def test_the_command_line_passes_views_on(monkeypatch, tmp_path):
    from achichi_notifier import __main__ as cli
    calls = []
    monkeypatch.setattr(milestone_cli, "cmd_add", lambda cfg, urls, views: calls.append(("add", urls, views)) or 0)
    monkeypatch.setattr(milestone_cli, "cmd_remove", lambda cfg, url, views: calls.append(("remove", url, views)) or 0)
    monkeypatch.setattr(milestone_cli, "cmd_list", lambda cfg: calls.append(("list",)) or 0)
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    for words in (["milestone", VID, VID2, "--views", "300万"], ["milestone", "--remove", VID, "--views", "300万"],
                  ["milestone", "--list"], ["milestone"]):
        assert cli.main(["--env-file", str(env), *words]) == 0
    assert calls == [("add", [VID, VID2], "300万"), ("remove", VID, "300万"), ("list",), ("list",)]


def test_cli_removes_only_the_goal_named(cli, tmp_path):
    cfg, _ = cli
    assert milestone_cli.cmd_add(cfg, [VID], "200万") == 0
    assert milestone_cli.cmd_add(cfg, [VID], "300万") == 0
    assert milestone_cli.cmd_remove(cfg, VID, "300万") == 0
    entries = _state(tmp_path)["milestones"]
    assert entries[f"{VID}@3000000"]["done"] == "removed" and not entries[f"{VID}@{GOAL}"]["done"]


def test_cli_a_new_goal_starts_from_the_readings_kept(cli, tmp_path):
    cfg, _ = cli
    state = _state(tmp_path)
    state.setdefault("milestones", {})[f"{VID}@{GOAL}"] = _hourly(
        _entry(done="announced", hit=[T0, GOAL]), int(time.time()) - 6 * HOUR, 5, 1_995_000, lambda h: 1000)
    _write_state(tmp_path, state)
    assert milestone_cli.cmd_add(cfg, [VID], "300万") == 0
    entries = _state(tmp_path)["milestones"]
    kept = [p[0] for p in entries[f"{VID}@{GOAL}"]["points"]]
    assert [p[0] for p in entries[f"{VID}@3000000"]["points"]][:len(kept)] == kept


def test_preview_shows_a_round_number_already_passed(wired, monkeypatch, capsys):  # noqa: F811
    original = FakeYouTube.fetch_video_info
    monkeypatch.setattr(FakeYouTube, "fetch_video_info",
                        lambda self, ref: dataclasses.replace(original(self, ref), views=1_915_777))
    monkeypatch.setattr(FakeYouTube, "channel_id", "UC", raising=False)
    assert notifier.preview(wired, only={"milestone"}) == 0
    out = capsys.readouterr().out
    assert "--- [preview] milestone" in out and "100万回再生を突破しました" in out and "#views-1000000" in out
    assert "200万" not in out


def test_an_api_answer_without_a_list_of_items_is_an_api_error(monkeypatch):
    from achichi_notifier import youtube
    from achichi_notifier.youtube import YouTubeClient

    class Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"items": 5}

    monkeypatch.setattr(youtube.requests, "get", lambda *a, **k: Resp())
    with pytest.raises(YouTubeError, match="list of items"):
        YouTubeClient("UC", api_key="k").fetch_view_counts([VID])


def test_a_count_from_the_api_ends_a_run_of_failed_pages():
    state = State()
    state.milestones = {f"{VID}@{GOAL}": _entry(fails=FAIL_ALERT)}
    watch = MilestoneWatch(YT(counts={VID: 1_916_000}), _at(T0))
    watch.run(state, None)
    assert "fails" not in state.milestones[f"{VID}@{GOAL}"] and watch.problem is None


def test_the_pace_shown_follows_the_forecast_when_the_last_day_was_read_in_part():
    entry = _hourly(_entry(), D0, 72, 1_000_000, _evening_heavy)  # three days at 22,000
    _hourly(entry, D0 + 92 * HOUR, 3, entry["last"][1] + 10_000, _evening_heavy)  # 20 h unread, then 20-23 JST
    entry["goal"] = entry["last"][1] + 100_000
    fc = forecast(entry, _at(D0 + 95 * HOUR))
    assert abs(fc.per_day - 22_000) < 2_000  # not 72,000 from the three busy hours alone


def test_the_forecast_names_another_channel_s_video_by_its_channel(monkeypatch):
    monkeypatch.setattr(milestones, "FORECAST_HOUR", FORECAST_HOUR)
    state = State()
    state.milestones = {f"{VID}@{GOAL}": _hourly(_entry(channel="Other Ch.", channel_id="UCother"),
                                                 D0 - 9 * HOUR, 6, 1_990_000, lambda h: 1000)}
    yt = YT()
    yt.channel_id = "UCmela"
    meta = milestones.ChannelMeta("Mela Ch.", None, None)
    payload = MilestoneWatch(yt, _at(D0 - 3 * HOUR)).forecast_notice(state, meta).payload
    assert payload["embeds"][0]["author"] == {"name": "Other Ch."}


def _gone_entry(tmp_path, **extra):
    state = _state(tmp_path)
    state.setdefault("milestones", {})[f"{VID}@{GOAL}"] = _entry(
        done="gone", unreported=True, gone_since="2027-01-14T08:00:00+00:00", **extra)
    _write_state(tmp_path, state)


def test_a_video_given_up_as_gone_reaches_the_admin_channel_even_after_other_alerts(wired, tmp_path):  # noqa: F811
    _gone_entry(tmp_path)
    state = _state(tmp_path)
    state["alerts"]["milestones"] = datetime.now(timezone.utc).isoformat()  # an API alert went out just now
    _write_state(tmp_path, state)
    Discord.fail = {"999": 503}
    _run(wired)
    assert _state(tmp_path)["milestones"][f"{VID}@{GOAL}"]["unreported"]  # not sent: tried again
    Discord.fail = {}
    _run(wired)
    [alert] = [p["content"] for c, p, _ in Discord.posted if c == "999"]
    assert "通知しませんでした" in alert and f"title {VID}" in alert and "01/14 17:00" in alert
    assert "unreported" not in _state(tmp_path)["milestones"][f"{VID}@{GOAL}"]
    _run(wired)
    assert len([c for c, _, _ in Discord.posted if c == "999"]) == 1  # once
    state = _state(tmp_path)
    state["milestones"][f"{VID2}@{GOAL}"] = _entry(VID2, done="gone", unreported=True,
                                                    gone_since="2027-01-14T09:00:00+00:00")
    _write_state(tmp_path, state)
    _run(wired)
    assert len([c for c, _, _ in Discord.posted if c == "999"]) == 2  # another one the same day goes too


# ---------------------------------------------------------------------- near the goal


def test_the_recent_pace_is_from_readings_at_least_ten_minutes_apart():
    entry = _entry()
    record(entry, T0, 1_000)
    assert recent_rate(entry) is None  # one reading
    record(entry, T0 + RATE_SPAN - 1, 1_100)
    assert recent_rate(entry) is None  # too close together to say
    record(entry, T0 + 900, 1_300)
    assert recent_rate(entry) == pytest.approx(300 / 900)
    record(entry, T0 + 1_000, 900)  # YouTube lowered the count below the earlier one: no growth, never negative
    assert recent_rate(entry) == 0
    apart = _entry(points=[[T0, 1_000]], last=[T0 + MAX_PAIR_GAP + 1, 9_000])
    assert recent_rate(apart) is None  # says nothing about the hours between


def _near(short, at=T0 + HOUR, **extra):
    """Read an hour before `at` and at `at`, 1 view a second, `short` views from the goal."""
    return _entry(points=[[at - HOUR, GOAL - short - HOUR]], last=[at, GOAL - short], **extra)


def test_close_means_the_recent_pace_could_reach_the_goal_before_the_next_run():
    now = _at(T0 + HOUR)
    assert close(_near(CLOSE_LOOK), now)  # 1 view a second: CLOSE_LOOK seconds away
    assert not close(_near(CLOSE_LOOK + 1), now)
    assert not close(_near(100), _at(T0 + HOUR + RUN_EVERY + 1))  # not read lately
    assert not close(_near(100, hit=[T0, GOAL]), now)  # reached: due for its notice
    assert not close(_near(100, done="removed"), now)
    assert not close(_entry(last=[T0 + HOUR, GOAL - 1]), now)  # no pace known yet
    still = _entry(points=[[T0, GOAL - 1]], last=[T0 + HOUR, GOAL - 1])
    assert not close(still, now)  # not growing


def _two_waiting():
    state = State()
    state.milestones = {f"{VID}@{GOAL}": _entry(points=[[T0 - HOUR, GOAL - 3_700]]),
                        f"{VID2}@{GOAL}": _entry(VID2, points=[[T0 - HOUR, 1_000_000]])}
    return state


def test_only_this_run_s_api_counts_make_videos_close():
    state = _two_waiting()
    watch = MilestoneWatch(YT(counts={VID: GOAL - 100, VID2: 1_000_100}), _at(T0))
    watch.run(state, None)
    assert watch.closing(state, _at(T0)) == [VID]  # 1 view a second, 100 to go; VID2 is far off
    state = _two_waiting()
    pages = MilestoneWatch(YT(api=False, pages={VID: {"views": GOAL - 100}, VID2: {"views": 1_000_100}}), _at(T0))
    pages.run(state, None)
    assert state.milestones[f"{VID}@{GOAL}"]["last"] == [T0, GOAL - 100] and pages.closing(state, _at(T0)) == []
    state = _two_waiting()
    failed = MilestoneWatch(YT(fail="quota", pages={VID: {"views": GOAL - 100}}), _at(T0))
    failed.run(state, None)
    assert failed.closing(state, _at(T0)) == []  # never read the watch pages every minute


def test_a_recheck_reads_the_close_videos_and_announces_one_that_reached_its_goal():
    state = _two_waiting()
    yt = YT(counts={VID: GOAL - 100, VID2: 1_000_100})
    watch = MilestoneWatch(yt, _at(T0))
    assert watch.run(state, None) == []
    yt.counts[VID] = GOAL - 40
    assert watch.recheck(state, None, _at(T0 + 60)) == [] and yt.api_calls[-1] == [VID]
    yt.counts[VID] = GOAL + 5
    [notice] = watch.recheck(state, None, _at(T0 + 120))
    entry = state.milestones[f"{VID}@{GOAL}"]
    assert notice.key == f"{VID}@{GOAL}" and notice.payload["content"].startswith(CONTENT)
    assert entry["hit"] == [T0 + 120, GOAL + 5] and entry["title"] == f"new title {VID}"  # as the page shows it now
    assert notice.sort_key == _at(T0 + 120)
    calls = len(yt.api_calls)
    assert watch.closing(state, _at(T0 + 120)) == [] and watch.recheck(state, None, _at(T0 + 180)) == []
    assert len(yt.api_calls) == calls  # nothing close: no call


def test_a_failed_recheck_ends_the_reads_near_the_goal_for_the_run():
    state = _two_waiting()
    yt = YT(counts={VID: GOAL - 100})
    watch = MilestoneWatch(yt, _at(T0))
    watch.run(state, None)
    yt.fail = "quota"
    assert watch.recheck(state, None, _at(T0 + 60)) == []
    yt.fail = None
    assert watch.closing(state, _at(T0 + 60)) == [] and watch.recheck(state, None, _at(T0 + 120)) == []
    assert len(yt.api_calls) == 2


def _close_to_goal(tmp_path, video, short=300):
    """Read an hour ago at 1 view a second: `short` views from the goal now (on the real clock)."""
    now = int(time.time())
    state = _state(tmp_path)
    state.setdefault("milestones", {})[f"{video}@{GOAL}"] = _entry(points=[[now - HOUR, GOAL - short - HOUR]])
    _write_state(tmp_path, state)


def _counts(monkeypatch, *values):
    """The API gives these counts of VID, one call after another (the last one from then on)."""
    calls = []

    def fetch_view_counts(self, ids):
        calls.append(list(ids))
        return {VID: values[min(len(calls), len(values)) - 1]}

    monkeypatch.setattr(FakeYouTube, "api_key", "key", raising=False)
    monkeypatch.setattr(FakeYouTube, "fetch_view_counts", fetch_view_counts, raising=False)
    return calls


def test_near_the_goal_the_run_reads_again_every_minute_and_announces_at_once(wired, tmp_path, monkeypatch, clock):  # noqa: F811
    _destinations(tmp_path)
    _close_to_goal(tmp_path, VID)
    calls = _counts(monkeypatch, GOAL - 300, GOAL - 200, GOAL + 20)
    FakeYouTube.videos = [_ref_new(), *FakeYouTube.videos]
    _run(wired)
    assert clock.slept == [CLOSE_EVERY, CLOSE_EVERY] and calls == [[VID]] * 3
    assert sorted(_milestone_posts()) == sorted(["1", OWN, FRIEND])  # never "old"
    first = [p["embeds"][0]["url"] for _, p, _ in Discord.posted][0]
    assert first == "https://www.youtube.com/watch?v=new00000001"  # the run's own notices went first
    entry = _state(tmp_path)["milestones"][f"{VID}@{GOAL}"]
    assert entry["done"] == "announced" and entry["hit"][1] == GOAL + 20
    _run(wired)
    assert len(_milestone_posts()) == 3 and clock.slept == [CLOSE_EVERY] * 2  # never twice


def test_the_reads_near_the_goal_end_in_time_for_the_next_run(wired, tmp_path, monkeypatch, clock):  # noqa: F811
    _close_to_goal(tmp_path, VID)
    calls = _counts(monkeypatch, GOAL - 300)
    _run(wired)
    reads = math.ceil(CLOSE_UNTIL / CLOSE_EVERY)  # every minute, the last one at CLOSE_UNTIL
    assert len(clock.slept) == reads and sum(clock.slept) == CLOSE_UNTIL and max(clock.slept) == CLOSE_EVERY
    assert len(calls) == 1 + reads and _milestone_posts() == []
    clock.slept.clear()
    calls.clear()

    def slow(self, ids):  # the rest of the run took long: too little time left to wait
        clock.spent = CLOSE_UNTIL - CLOSE_MIN_WAIT + 1
        calls.append(list(ids))
        return {VID: GOAL - 300}
    monkeypatch.setattr(FakeYouTube, "fetch_view_counts", slow, raising=False)
    _run(wired)
    assert clock.slept == [] and len(calls) == 1


def test_no_reads_near_the_goal_when_stopped_or_nobody_takes_milestones(wired, tmp_path, monkeypatch, clock):  # noqa: F811
    from achichi_notifier import control
    _close_to_goal(tmp_path, VID)
    calls = _counts(monkeypatch, GOAL - 300, GOAL + 20)
    monkeypatch.setattr(control, "pause_reason", lambda cfg, discord: "stop marker")
    _run(wired)
    assert clock.slept == [] and len(calls) == 1
    answers = iter([None, "stop marker"])  # stopped while waiting: no read after it
    monkeypatch.setattr(control, "pause_reason", lambda cfg, discord: next(answers))
    _close_to_goal(tmp_path, VID)
    calls.clear()
    _run(wired)
    assert clock.slept == [CLOSE_EVERY] and len(calls) == 1 and _milestone_posts() == []
    monkeypatch.setattr(control, "pause_reason", lambda cfg, discord: None)
    clock.slept.clear()
    calls.clear()
    _close_to_goal(tmp_path, VID)
    wants = dests.Destination.wants
    monkeypatch.setattr(dests.Destination, "wants", lambda self, kind: kind != "milestone" and wants(self, kind))
    _run(wired)  # no destination takes milestones
    assert clock.slept == [] and len(calls) == 1


def test_a_goal_reached_near_the_end_that_reached_nobody_goes_with_the_next_run(wired, tmp_path, monkeypatch, clock):  # noqa: F811
    _destinations(tmp_path)
    _close_to_goal(tmp_path, VID)
    _counts(monkeypatch, GOAL - 300, GOAL + 20)
    Discord.fail = {"1": 503, OWN: 503, FRIEND: 503}
    _run(wired)
    entry = _state(tmp_path)["milestones"][f"{VID}@{GOAL}"]
    assert clock.slept == [CLOSE_EVERY] and entry["hit"][1] == GOAL + 20 and not entry.get("done")
    Discord.fail = {}
    _run(wired)
    assert sorted(_milestone_posts()) == sorted(["1", OWN, FRIEND])
    assert clock.slept == [CLOSE_EVERY]  # due already: no more waiting


def test_the_last_read_near_the_goal_leaves_time_before_the_task_limit():
    """install.ps1 stops a run at -ExecutionTimeLimit and starts one every -IntervalMinutes."""
    script = (Path(__file__).resolve().parent.parent / "deploy" / "windows" / "install.ps1").read_text()
    limit = int(re.search(r"-ExecutionTimeLimit \(New-TimeSpan -Minutes (\d+)\)", script).group(1)) * 60
    every = int(re.search(r"\[int\]\$IntervalMinutes = (\d+)", script).group(1)) * 60
    assert RUN_EVERY == every
    assert CLOSE_UNTIL + milestones.CLOSE_SLACK + 50 <= limit  # the last read, sending and the save fit


def test_the_pace_of_a_long_history_is_the_last_hour_s():
    entry = _entry()
    for k in range(2 * 24 * 12):  # every run for 2 days: 1 view a second, then 3 the last hour
        ts = T0 + k * 300
        record(entry, ts, k * 300 if ts < T0 + 47 * HOUR else 47 * HOUR + (ts - T0 - 47 * HOUR) * 3)
    assert len(entry["points"]) > 40  # hourly readings kept for days
    assert recent_rate(entry) == pytest.approx(3, rel=0.1)
    entry["goal"] = entry["last"][1] + 1_000
    assert close(entry, _at(entry["last"][0]))  # 3 a second: within CLOSE_LOOK


def test_only_videos_the_api_gave_are_read_again():
    state = _two_waiting()
    state.milestones[f"{VID2}@{GOAL}"]["points"] = [[T0 - HOUR, GOAL - 3_700]]
    yt = YT(counts={VID: GOAL - 100}, pages={VID2: {"views": GOAL - 100}})  # the API leaves VID2 out
    watch = MilestoneWatch(yt, _at(T0))
    watch.run(state, None)
    assert state.milestones[f"{VID2}@{GOAL}"]["last"] == [T0, GOAL - 100]  # from its watch page
    assert watch.closing(state, _at(T0)) == [VID]
    yt.counts = {}  # now it leaves VID out too
    assert watch.recheck(state, None, _at(T0 + 60)) == [] and watch.closing(state, _at(T0 + 60)) == []


def test_no_reads_near_the_goal_in_a_dry_run(wired, tmp_path, monkeypatch, clock, capsys):  # noqa: F811
    _close_to_goal(tmp_path, VID)
    calls = _counts(monkeypatch, GOAL - 300, GOAL + 20)
    notifier.run(wired, role="primary", dry_run=True)
    assert clock.slept == [] and len(calls) == 1


def test_a_goal_read_near_the_end_is_stamped_when_it_was_read(wired, tmp_path, monkeypatch, clock):  # noqa: F811
    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(seconds=clock())
    monkeypatch.setattr(notifier, "datetime", Now)
    _close_to_goal(tmp_path, VID)
    _counts(monkeypatch, GOAL - 300, GOAL - 200, GOAL + 20)
    start = time.time()
    _run(wired)
    entry = _state(tmp_path)["milestones"][f"{VID}@{GOAL}"]
    assert entry["done"] == "announced" and entry["hit"][0] >= start + 2 * CLOSE_EVERY - 1


def test_a_failing_read_near_the_goal_never_loses_the_run(wired, tmp_path, monkeypatch, clock):  # noqa: F811
    _close_to_goal(tmp_path, VID)
    _counts(monkeypatch, GOAL - 300)

    def boom(self, state, meta, now):
        raise RuntimeError("bad entry")
    monkeypatch.setattr(MilestoneWatch, "recheck", boom)
    FakeYouTube.videos = [_ref_new(), *FakeYouTube.videos]
    state = _state(tmp_path)
    state["runners"]["primary"]["last_run"] = "2000-01-01T00:00:00+00:00"
    _write_state(tmp_path, state)
    assert _run(wired) == 0
    assert [p["embeds"][0]["url"] for _, p, _ in Discord.posted] == ["https://www.youtube.com/watch?v=new00000001"]
    state = _state(tmp_path)  # the run went to its end and saved
    assert state["runners"]["primary"]["last_run"] > "2026" and "new00000001" in state["videos"]


def test_a_run_stopped_while_waiting_keeps_what_it_sent(wired, tmp_path, monkeypatch, clock):  # noqa: F811
    _close_to_goal(tmp_path, VID)
    _counts(monkeypatch, GOAL - 300)

    def killed(seconds):  # the task's time limit ends the process
        raise KeyboardInterrupt
    monkeypatch.setattr(notifier, "_sleep", killed)
    FakeYouTube.videos = [_ref_new(), *FakeYouTube.videos]
    with pytest.raises(KeyboardInterrupt):
        _run(wired)
    assert "new00000001" in _state(tmp_path)["videos"]  # saved before waiting: never sent again


def _meanwhile(monkeypatch, clock, change):
    """`change` is made to the stored state during the first wait (as the CLI would)."""
    def sleep(seconds):
        if not clock.slept:
            change()
        clock.slept.append(seconds)
    monkeypatch.setattr(notifier, "_sleep", sleep)


def test_a_removal_or_destination_change_while_waiting_counts(wired, tmp_path, monkeypatch, clock):  # noqa: F811
    _destinations(tmp_path)
    _close_to_goal(tmp_path, VID)
    _counts(monkeypatch, GOAL - 300, GOAL + 20)

    def remove():
        store = FileStateStore(tmp_path / "state.json")
        state = store.load()
        state.milestones[f"{VID}@{GOAL}"].update(done="removed", reg="2099-01-01T00:00:00+00:00")
        store.save(state)
    _meanwhile(monkeypatch, clock, remove)
    _run(wired)
    assert _milestone_posts() == [] and _state(tmp_path)["milestones"][f"{VID}@{GOAL}"]["done"] == "removed"

    clock.slept.clear()
    _close_to_goal(tmp_path, VID)
    _counts(monkeypatch, GOAL - 300, GOAL + 20)

    def drop_friend():
        store = FileStateStore(tmp_path / "state.json")
        state = store.load()
        state.destinations["friend"]["kinds"] = [k for k in dests.DEFAULT_KINDS if k != "milestone"]
        state.destinations_updated = "2099-06-01T00:00:00+00:00"
        store.save(state)
    _meanwhile(monkeypatch, clock, drop_friend)
    _run(wired)
    assert sorted(_milestone_posts()) == sorted(["1", OWN])


def test_a_stop_seen_while_waiting_silences_the_rest_of_the_run(wired, tmp_path, monkeypatch, clock):  # noqa: F811
    from achichi_notifier import control
    _destinations(tmp_path)
    _close_to_goal(tmp_path, VID)
    _counts(monkeypatch, GOAL - 300)
    FakeYouTube.videos = [_ref_new(), *FakeYouTube.videos]
    Discord.fail = {FRIEND: 403}  # an alert for #管理 would follow
    answers = iter([None, "stop marker"])
    monkeypatch.setattr(control, "pause_reason", lambda cfg, discord: next(answers))
    _run(wired)
    assert clock.slept == [CLOSE_EVERY] and not [c for c, _, _ in Discord.posted if c == "999"]



def test_a_recheck_never_touches_another_goal_of_the_video_already_settled_or_due():
    state = _two_waiting()
    state.milestones[f"{VID}@1500000"] = _entry(goal=1_500_000, done="announced", at=REG, hit=[T0 - 24 * HOUR, 1_500_100])
    state.milestones[f"{VID}@1900000"] = _entry(goal=1_900_000, hit=[T0 - HOUR, 1_900_050])  # due: no destination yet
    yt = YT(counts={VID: GOAL - 100, VID2: 1_000_100})
    watch = MilestoneWatch(yt, _at(T0))
    watch.run(state, None)
    yt.counts[VID] = GOAL + 5
    assert [n.key for n in watch.recheck(state, None, _at(T0 + 60))] == [f"{VID}@{GOAL}"]
    assert state.milestones[f"{VID}@1500000"]["hit"] == [T0 - 24 * HOUR, 1_500_100]
    assert state.milestones[f"{VID}@1900000"]["hit"] == [T0 - HOUR, 1_900_050]


def test_a_goal_nobody_takes_any_more_after_a_wait_is_held_not_settled(wired, tmp_path, monkeypatch, clock):  # noqa: F811
    _close_to_goal(tmp_path, VID)
    calls = _counts(monkeypatch, GOAL - 300, GOAL + 20)
    wants = dests.Destination.wants

    def nobody():  # every destination stops taking milestones while the run waits
        monkeypatch.setattr(dests.Destination, "wants", lambda self, kind: kind != "milestone" and wants(self, kind))
    _meanwhile(monkeypatch, clock, nobody)
    _run(wired)
    entry = _state(tmp_path)["milestones"][f"{VID}@{GOAL}"]
    assert _milestone_posts() == [] and len(calls) == 1 and not entry.get("done") and not entry.get("hit")

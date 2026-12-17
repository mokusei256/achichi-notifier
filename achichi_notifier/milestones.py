"""View-count milestones of videos registered with `milestone` (e.g. 2,000,000 views).

Every full run reads the view counts of the registered videos in one YouTube Data API call
(videos.list: one quota unit per run, with YOUTUBE_API_KEY). Without a key, or when the call
fails, the watch pages are read instead: at most LOOKS_PER_RUN per run, each again after half
the forecast time to the goal (between MIN_GAP and MAX_GAP). A video that could reach its goal
before the next run (close()) is read again every CLOSE_EVERY within the run, with the API only
(MilestoneWatch.closing / recheck, notifier.run). The first reading at or past the
goal is kept ("hit") and announced once, to every destination taking "milestone" notices; a
notice that reached nobody is tried again in the next runs, and one no destination takes yet is
held until one does (notifier.check_milestones).

About one reading an hour is kept for KEEP_POINTS, for the forecast of when the goal is reached
(forecast(): the hour-of-day pace of the last days, recent days weighing more), sent once a day
from FORECAST_HOUR (JST) to the destinations taking "forecast" notices (the user's own server).

Shared state (State.milestones): "<video id>@<goal>" -> {
    video, goal: the view count to announce,
    reg: when `milestone` registered (or removed) it (the newer one wins on merge),
    done: None while waiting, "announced", "removed" (`milestone --remove`), "gone" (the video
    was deleted or made private), at: when done, reg or hit last changed,
    hit: [unix time, views] of the first reading at or past the goal (due for the notice),
    last: [unix time, views] the newest reading, points: [[unix time, views], ...] about hourly,
    next: when its watch page is due (only read when the API gives no count),
    fails: watch-page reads that failed in a row, gone_since: the first of the watch pages saying
    "deleted / private" in a row (GONE_AFTER of them settle it), fc: the JST date of the last
    forecast sent, title, thumb, published, channel, channel_id: from its watch page}.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from . import render
from .state import parse_time
from .youtube import ChannelMeta, VideoInfo, VideoRef, YouTubeClient, YouTubeError

log = logging.getLogger(__name__)

JST = timezone(timedelta(hours=9))
HOUR = 3600
DAY = 86400
POINT_EVERY = 55 * 60  # one kept reading about every hour (runs come every 5 minutes)
KEEP_POINTS = 14 * DAY
MAX_POINTS = 400
LOOKS_PER_RUN = 2  # watch pages per run when the API gives no count
MIN_GAP = timedelta(minutes=5)
MAX_GAP = timedelta(hours=1)
RUN_SLACK = timedelta(minutes=1)  # runs start a few seconds apart from the 5-minute grid
SETTLED_KEEP_DAYS = 365  # settled entries stay this long, so an old copy never brings one back
MAX_ENTRIES = 200
FORECAST_HOUR = 21  # the daily forecast goes out with the first run from this hour on (JST)
MAX_FORECASTS = 10  # embeds in one Discord message
GONE_AFTER = timedelta(hours=24)  # a watch page saying "deleted / private" this long: stop watching
FAIL_ALERT = 12  # watch-page reads failing in a row before #管理 hears of it
STALE = timedelta(hours=1)  # a forecast from readings older than this says when they were read
# Near the goal (API only, notifier.run): after its notices, a run reads the videos close to their
# goal again every CLOSE_EVERY, the last time at CLOSE_UNTIL into the run, and announces one that
# reached it at once. The scheduled task stops a run at 4 minutes (install.ps1) and the next one
# starts at 5: what comes after the last read (sending, the state save) keeps over a minute.
RUN_EVERY = 5 * 60  # seconds between runs (install.ps1 -IntervalMinutes)
CLOSE_EVERY = 60  # seconds between the reads near the goal
CLOSE_UNTIL = 170  # seconds into the run: the last read near the goal
CLOSE_MIN_WAIT = 20  # less time than this left: no more waiting
CLOSE_SLACK = 15  # a read that would start later than CLOSE_UNTIL by more than this is skipped
CLOSE_LOOK = 12 * 60  # close: the recent pace reaches the goal within this (twice the time to the
# next run's reading, with slack, for a faster spell)
RATE_SPAN = 10 * 60  # the recent pace: from the newest reading and one at least this much older
# forecast()
MIN_SPAN = 3 * HOUR  # readings needed before any forecast
PROFILE_SPAN = DAY  # less than this: the average pace so far, no hour-of-day pattern
HALF_LIFE = 2 * DAY  # how fast older readings stop counting for the pace
MAX_PAIR_GAP = 6 * HOUR  # two readings further apart say nothing about the hours between
FULL_DAY = 20 * HOUR  # a JST day this well covered counts for the early / late range
RANGE_DAYS = 7
HORIZON = 366 * DAY
WEEKDAYS = "月火水木金土日"
NOT_READABLE_KINDS = ("live_upcoming", "live_now", "premiere")  # the count is something else then


# ---------------------------------------------------------------------- numbers


_GOAL = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)(億|万)?回?(?:再生)?")


def parse_goal(text: str) -> int:
    """"200万", "200万回", "2,000,000", "1.5億" -> a whole number of views (ValueError otherwise)."""
    match = _GOAL.fullmatch(unicodedata.normalize("NFKC", text).strip().replace(" ", ""))
    if not match:
        raise ValueError(text)
    try:
        value = Decimal(match.group(1).replace(",", "")) * {"億": 10 ** 8, "万": 10 ** 4, None: 1}[match.group(2)]
    except InvalidOperation:
        raise ValueError(text) from None
    if value <= 0 or value != value.to_integral_value():
        raise ValueError(text)
    return int(value)


def _step(views: int) -> int:
    return 10 ** max(len(str(max(views, 1))) - 1, 1)


def default_goal(views: int) -> int:
    """The next round number: its first digit one up (1,915,777 -> 2,000,000; 85,000 -> 90,000)."""
    step = _step(views)
    return (views // step + 1) * step


def passed_goal(views: int) -> int | None:
    """The round number last passed (1,915,777 -> 1,000,000), for a preview."""
    step = _step(views)
    return (views // step) * step or None


# ---------------------------------------------------------------------- entries


def _pair(value) -> tuple[int, int] | None:
    if (isinstance(value, (list, tuple)) and len(value) == 2
            and all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in value)):
        return int(value[0]), int(value[1])
    return None


def goal_of(entry: dict) -> int | None:
    goal = entry.get("goal")
    return goal if isinstance(goal, int) and not isinstance(goal, bool) and goal > 0 else None


def waiting(entry: dict) -> bool:
    """Registered, not settled: read every run until it is reached."""
    return isinstance(entry, dict) and not entry.get("done") and goal_of(entry) is not None


def due(entry: dict) -> bool:
    """Reached, not announced yet."""
    return waiting(entry) and _pair(entry.get("hit")) is not None


def readings(entry: dict) -> list[tuple[int, int]]:
    """Kept readings and the newest one, oldest first, one per time."""
    found = {}
    for value in [*(entry.get("points") or []), entry.get("last")]:
        if (pair := _pair(value)) is not None:
            found[pair[0]] = pair[1]
    return sorted(found.items())


def record(entry: dict, ts: int, views: int) -> None:
    entry["last"] = [ts, views]
    points = [p for p in (_pair(v) for v in entry.get("points") or []) if p is not None and p[0] <= ts]
    if not points or ts - points[-1][0] >= POINT_EVERY:
        points.append((ts, views))
    entry["points"] = [list(p) for p in points if p[0] >= ts - KEEP_POINTS][-MAX_POINTS:]


def recent_rate(entry: dict) -> float | None:
    """Views a second between the newest reading and the newest one at least RATE_SPAN older
    (None without such a pair, or when that one is over MAX_PAIR_GAP older)."""
    found = readings(entry)
    if not found:
        return None
    ts, views = found[-1]
    for then, before in reversed(found[:-1]):
        if ts - then >= RATE_SPAN:
            return max(0.0, (views - before) / (ts - then)) if ts - then <= MAX_PAIR_GAP else None
    return None


def close(entry: dict, now: datetime) -> bool:
    """Waiting, not reached, read within RUN_EVERY, and at the recent pace reaching the goal
    within CLOSE_LOOK: read again before the run ends (MilestoneWatch.closing)."""
    if not waiting(entry) or due(entry) or not isinstance(entry.get("video"), str):
        return False
    last, rate = _pair(entry.get("last")), recent_rate(entry)
    if last is None or not rate or now.timestamp() - last[0] > RUN_EVERY:
        return False
    return goal_of(entry) - last[1] <= rate * CLOSE_LOOK


def settle(entry: dict, done: str, now_iso: str) -> None:
    entry.update(done=done, at=now_iso)
    entry.pop("next", None)
    if done == "gone":
        entry.pop("points", None)  # kept otherwise: the next goal of the video starts from them


def _rank(entry: dict) -> int:
    return 2 if entry.get("done") else 1 if _pair(entry.get("hit")) else 0


def _wins(theirs: dict, mine: dict) -> bool:
    """Announced always wins (never twice); else the newer `milestone` registration or removal;
    between copies of one registration the more settled (done > reached > waiting)."""
    a_theirs, a_mine = theirs.get("done") == "announced", mine.get("done") == "announced"
    if a_theirs != a_mine:
        return a_theirs
    never = datetime.min.replace(tzinfo=timezone.utc)
    reg_theirs, reg_mine = parse_time(theirs.get("reg")) or never, parse_time(mine.get("reg")) or never
    if reg_theirs != reg_mine:
        return reg_theirs > reg_mine
    return _rank(theirs) > _rank(mine)


def merge(mine: dict, theirs: dict) -> dict:
    """One entry from two copies (State.merge_from): the winner (see _wins), with every reading
    either copy kept, the earliest hit of the same registration and the latest stamps."""
    keep, drop = (dict(theirs), mine) if _wins(theirs, mine) else (dict(mine), theirs)
    if not keep.get("done") or keep.get("done") == "removed":
        lasts = [p for p in (_pair(keep.get("last")), _pair(drop.get("last"))) if p]
        if lasts:
            keep["last"] = list(max(lasts))
        both = {p[0]: p[1] for e in (drop, keep) for p in map(_pair, e.get("points") or []) if p}
        points: list[list[int]] = []
        for ts in sorted(both):  # thinned as record() keeps them
            if not points or ts - points[-1][0] >= POINT_EVERY:
                points.append([ts, both[ts]])
        newest = max([*both, *(p[0] for p in lasts)], default=0)
        keep["points"] = [p for p in points if p[0] >= newest - KEEP_POINTS][-MAX_POINTS:]
    hit_keep, hit_drop = _pair(keep.get("hit")), _pair(drop.get("hit"))
    if (keep.get("reg") == drop.get("reg") and not keep.get("done") and hit_drop
            and (hit_keep is None or hit_drop[0] < hit_keep[0])):
        keep["hit"] = list(hit_drop)
    for stamp in ("next", "fc"):
        values = [v for v in (keep.get(stamp), drop.get(stamp)) if isinstance(v, str)]
        if values:
            keep[stamp] = max(values)
    return keep


def prune(entries: dict[str, dict], now: datetime) -> dict[str, dict]:
    """Waiting entries are kept whatever their age; settled ones for SETTLED_KEEP_DAYS."""
    cutoff = now - timedelta(days=SETTLED_KEEP_DAYS)
    kept = [(k, v) for k, v in entries.items() if isinstance(v, dict) and (
        not v.get("done") or (t := parse_time(v.get("at"))) is None or t >= cutoff)]
    kept.sort(key=lambda kv: (not kv[1].get("done"), str(kv[1].get("at") or "")), reverse=True)
    return dict(kept[:MAX_ENTRIES])


# ---------------------------------------------------------------------- forecast


@dataclass
class Forecast:
    eta: datetime  # when the count most likely reaches the goal
    early: datetime | None  # at the pace of the fastest recent day
    late: datetime | None  # at the pace of the slowest recent day
    per_day: float  # views a day lately
    linear: bool  # less than PROFILE_SPAN of readings: the average pace so far
    views: int  # the newest reading
    read: datetime  # when it was read


def _hour_of(ts: int) -> int:
    return (ts // HOUR + 9) % 24  # JST is a whole number of hours ahead of UTC


def _pieces(points: list[tuple[int, int]]):
    """(start, seconds, views a second) for each hour-or-less piece between readings close enough."""
    for (t0, v0), (t1, v1) in zip(points, points[1:]):
        if not 0 < t1 - t0 <= MAX_PAIR_GAP:
            continue
        rate = max(0, v1 - v0) / (t1 - t0)  # a count YouTube lowered: no growth, never negative
        t = t0
        while t < t1:
            end = min(t1, (t // HOUR + 1) * HOUR)
            yield t, end - t, rate
            t = end


def _project(profile: list[float], start: int, remaining: int) -> datetime | None:
    t, need, limit = start, float(remaining), start + HORIZON
    while t < limit:
        end = (t // HOUR + 1) * HOUR
        rate = profile[_hour_of(t)]
        gain = rate * (end - t)
        if rate > 0 and gain >= need:
            return datetime.fromtimestamp(t + need / rate, timezone.utc)
        need -= gain
        t = end
    return None


def _daily_paces(points: list[tuple[int, int]]) -> list[float]:
    """Views a day of each JST day the readings cover well (not the last, unfinished one)."""
    added: dict[int, float] = {}
    covered: dict[int, float] = {}
    for start, seconds, rate in _pieces(points):
        day = (start + 9 * HOUR) // DAY
        added[day] = added.get(day, 0.0) + rate * seconds
        covered[day] = covered.get(day, 0.0) + seconds
    last_day = (points[-1][0] + 9 * HOUR) // DAY
    return [added[d] / covered[d] * DAY for d in sorted(covered) if d != last_day and covered[d] >= FULL_DAY]


def covered(entry: dict) -> int:
    """Seconds its readings cover: only readings close enough to each other (MAX_PAIR_GAP) say
    how the count grew between them."""
    return sum(seconds for _, seconds, _ in _pieces(readings(entry)))


def forecast(entry: dict, now: datetime) -> Forecast | None:
    """When the entry's count reaches its goal, from its readings; None while they cover too
    little (MIN_SPAN), with no growth, or when the goal is more than a year away."""
    goal = goal_of(entry)
    points = readings(entry)
    if goal is None or len(points) < 2:
        return None
    last_ts, last_views = points[-1]
    remaining = goal - last_views
    span = covered(entry)
    if remaining <= 0 or span < MIN_SPAN:
        return None
    now_ts = now.timestamp()
    added, weighed = [0.0] * 24, [0.0] * 24  # by JST hour of day, recent readings weighing more
    for start, seconds, rate in _pieces(points):
        weight = 0.5 ** (max(0.0, now_ts - start) / HALF_LIFE)
        added[_hour_of(start)] += weight * rate * seconds
        weighed[_hour_of(start)] += weight * seconds
    if sum(weighed) <= 0 or sum(added) <= 0:
        return None
    mean = sum(added) / sum(weighed)
    linear = span < PROFILE_SPAN
    profile = [mean] * 24 if linear else [added[h] / weighed[h] if weighed[h] else mean for h in range(24)]
    eta = _project(profile, last_ts, remaining)
    if eta is None:
        return None
    early = late = None
    paces = _daily_paces(points)[-RANGE_DAYS:]
    if not linear and len(paces) >= 2:
        total = sum(profile) * HOUR
        fast, slow = max(paces), min(paces)
        early = _project([p * fast / total for p in profile], last_ts, remaining) if fast > 0 else None
        late = _project([p * slow / total for p in profile], last_ts, remaining) if slow > 0 else None
        early = min(early, eta) if early else None
        late = max(late, eta) if late else None
    recent_added = recent_covered = 0.0
    for start, seconds, rate in _pieces(points):
        if start >= last_ts - DAY:
            recent_added += rate * seconds
            recent_covered += seconds
    # the last day's pace when its readings cover nearly all of it, else the pace the forecast went by
    per_day = recent_added / recent_covered * DAY if recent_covered >= FULL_DAY else sum(profile) * HOUR
    return Forecast(eta=eta, early=early, late=late, per_day=per_day, linear=linear,
                    views=last_views, read=datetime.fromtimestamp(last_ts, timezone.utc))


def when(dt: datetime) -> str:
    """12/29（火）21時ごろ (JST, to the nearest hour)."""
    local = (dt + timedelta(minutes=30)).astimezone(JST)
    return f"{local:%m/%d}（{WEEKDAYS[local.weekday()]}）{local.hour}時ごろ"


def stamp(dt: datetime) -> str:
    """12/29 21:05 (JST)."""
    return dt.astimezone(JST).strftime("%m/%d %H:%M")


def forecast_text(entry: dict, now: datetime) -> str:
    """The forecast in one or two lines (the daily message and `milestone --list`)."""
    fc = forecast(entry, now)
    if fc is None:
        if covered(entry) < MIN_SPAN:
            return f"予想はまだ出せません（続けて読めた再生回数の記録が {MIN_SPAN // HOUR} 時間分たまってから）。"
        return "予想は出せません（記録のあいだ再生回数が増えていないか、1 年より先になります）。"
    if fc.eta <= now:
        text = f"予想していた {when(fc.eta)} を過ぎましたが、まだ届いたのを確かめられていません"
    else:
        text = f"予想 **{when(fc.eta)}**"
        if fc.early or fc.late:
            sides = [f"早ければ {when(fc.early)}" if fc.early else "",
                     f"遅ければ {when(fc.late)}" if fc.late else ""]
            text += f"（{'、'.join(s for s in sides if s)}）"
    text += f"\n最近の伸び 1 日あたり約 {round(fc.per_day):,} 回"
    if fc.linear:
        text += "（記録が 1 日分たまるまでは、ここまでの平均のペースで見積もっています）"
    if now - fc.read > STALE:
        text += f"\n最後に再生回数を読めたのは {stamp(fc.read)} です（それから読めていません）"
    return text


# ---------------------------------------------------------------------- checks


@dataclass
class Notice:
    key: str  # the State.milestones key ("forecast@<JST date>" for the daily forecast)
    payload: dict
    sort_key: datetime


def readable(info: VideoInfo) -> bool:
    return (not info.gone and info.from_watch_page and info.views is not None
            and info.kind not in NOT_READABLE_KINDS)


def describe(info: VideoInfo) -> dict:
    """What a notice shows of the video, from its watch page."""
    shown = {"title": info.title[:200], "thumb": info.thumbnail, "channel": info.channel_title,
             "channel_id": info.channel_id, "published": info.published.isoformat() if info.published else None}
    return {k: v for k, v in shown.items() if v}  # what the page does not give stays as it was


def meta_for(entry: dict, meta: ChannelMeta | None, channel_id: str | None) -> ChannelMeta | None:
    """The channel a notice about the entry's video names: this channel's, or for a video of
    another channel (registered by hand) that channel's name only."""
    if entry.get("channel_id") and channel_id and entry["channel_id"] != channel_id:
        return ChannelMeta(entry.get("channel")) if entry.get("channel") else None
    return meta


class MilestoneWatch:
    def __init__(self, yt: YouTubeClient, now: datetime):
        self.yt = yt
        self.now = now
        self.problems: list[str] = []  # for the #管理 alert (notifier._thumb_alert, what="milestones")
        self.pages: dict[str, VideoInfo] = {}  # watch pages read this run
        self.api_videos: set[str] = set()  # the API gave their counts: only they are read again (closing)

    @property
    def problem(self) -> str | None:
        return "／".join(self.problems) or None

    def _gap(self, entry: dict) -> timedelta:
        fc = forecast(entry, self.now)
        if fc is None:
            return MAX_GAP
        soonest = fc.early or fc.eta
        return min(MAX_GAP, max(MIN_GAP, (soonest - self.now) / 2))

    def run(self, state, meta: ChannelMeta | None) -> list[Notice]:
        """Read the counts of the waiting entries; the notices due (reached, not announced)."""
        now_iso = self.now.isoformat()
        ts = int(self.now.timestamp())
        reading = {k: e for k, e in state.milestones.items() if waiting(e) and not due(e)}
        videos = sorted({e["video"] for e in reading.values() if isinstance(e.get("video"), str)})
        counts: dict[str, int] = {}
        if videos and self.yt.api_key:
            try:
                counts = self.yt.fetch_view_counts(videos)
                self.api_videos = set(counts)
            except YouTubeError as exc:
                self.problems.append(f"YouTube Data API で再生回数を読めません（{exc}）。視聴ページで読んでいます")
                log.warning("view counts: %s; reading the watch pages instead", exc)
        looked: set[str] = set()
        never = datetime.min.replace(tzinfo=timezone.utc)
        missing = [v for v in videos if v not in counts]
        missing.sort(key=lambda v: min(parse_time(e.get("next")) or never
                                       for e in reading.values() if e.get("video") == v))
        for video in missing:
            entries = [e for e in reading.values() if e.get("video") == video]
            if min(parse_time(e.get("next")) or never for e in entries) > self.now + RUN_SLACK:
                continue
            if len(looked) >= LOOKS_PER_RUN:
                log.info("more than %d watch pages due for view counts; the rest wait for the next run",
                         LOOKS_PER_RUN)
                break
            looked.add(video)
            info = self.pages[video] = self.yt.fetch_video_info(VideoRef(video, title=entries[0].get("title")))
            if info.gone:
                self._gone(entries, now_iso)
            elif readable(info):
                counts[video] = info.views
                for entry in entries:
                    entry.update(describe(info), fails=0)
            else:
                for entry in entries:
                    entry["fails"] = int(entry.get("fails") or 0) + 1
        for entry in reading.values():
            views = counts.get(entry.get("video"))
            if views is not None:
                self._read(entry, ts, views, now_iso)
            if entry.get("video") in looked and not entry.get("done"):
                entry["next"] = (self.now + self._gap(entry)).isoformat()
            elif views is not None:
                entry.pop("next", None)
        failing = sorted({e.get("title") or e.get("video") for e in reading.values()
                          if waiting(e) and int(e.get("fails") or 0) >= FAIL_ALERT})
        if failing:
            self.problems.append(f"視聴ページで再生回数を読めない状態が続いています: {'、'.join(failing)}")
        for entry in state.milestones.values():
            if due(entry) and entry.get("hit") and int(entry["hit"][0]) == ts:
                self._refresh(entry)
        channel_id = getattr(self.yt, "channel_id", None)
        return [Notice(key, self.payload(entry, meta, channel_id),
                       datetime.fromtimestamp(entry["hit"][0], timezone.utc))
                for key, entry in sorted(state.milestones.items()) if due(entry)]

    @staticmethod
    def _read(entry: dict, ts: int, views: int, now_iso: str) -> bool:
        """A count read for the entry (from either source): kept; True when it reaches the goal."""
        entry.pop("gone_since", None)  # listed again: deleted / private was a passing state
        entry.pop("fails", None)  # read again
        record(entry, ts, views)
        if views < goal_of(entry):
            return False
        entry.update(hit=[ts, views], at=now_iso)
        log.info("milestone: %s reached %d views", entry["video"], goal_of(entry))
        return True

    def closing(self, state, now: datetime) -> list[str]:
        """The videos to read again before the run ends (notifier.run, every CLOSE_EVERY): those
        close to their goal (close()) whose counts the API gives (never the watch pages)."""
        return sorted({e["video"] for e in state.milestones.values()
                       if close(e, now) and e["video"] in self.api_videos})

    def recheck(self, state, meta: ChannelMeta | None, now: datetime) -> list[Notice]:
        """One more API read of the videos close to their goal: the notices of those that reached
        it now. A failed read ends the reads near the goal for this run (the next run reads again)."""
        videos = self.closing(state, now)
        if not videos:
            return []
        try:
            counts = self.yt.fetch_view_counts(videos)
        except YouTubeError as exc:
            self.api_videos = set()
            log.warning("view counts near the goal: %s; the next run reads them again", exc)
            return []
        self.api_videos -= set(videos) - set(counts)  # one the API no longer gives is left to the next run
        ts, now_iso = int(now.timestamp()), now.isoformat()
        reached = []
        for key, entry in sorted(state.milestones.items()):
            views = counts.get(entry.get("video")) if waiting(entry) and not due(entry) else None
            if views is not None and self._read(entry, ts, views, now_iso):
                self._refresh(entry)
                reached.append(key)
        channel_id = getattr(self.yt, "channel_id", None)
        return [Notice(key, self.payload(state.milestones[key], meta, channel_id),
                       datetime.fromtimestamp(ts, timezone.utc)) for key in reached]

    def _gone(self, entries: list[dict], now_iso: str) -> None:
        """The watch page says deleted / private: settled once it has said so for GONE_AFTER (a
        passing state, e.g. a video made private for a while, never loses the notice)."""
        for entry in entries:
            since = parse_time(entry.get("gone_since"))
            if since is None:
                entry["gone_since"] = now_iso
            elif self.now - since >= GONE_AFTER:
                settle(entry, "gone", now_iso)
                entry["unreported"] = True  # #管理 hears of it (gone_reports), however long that takes
                log.warning("milestone: %s has been gone (deleted or private) since %s; no longer watched",
                            entry.get("video"), entry.get("gone_since"))

    @staticmethod
    def gone_reports(state) -> tuple[list[str], str | None]:
        """Entries settled as gone that #管理 has not heard of yet: their keys and the report
        (sent with notifier._thumb_alert, what="milestones_gone"; reported() clears them)."""
        keys = sorted(k for k, e in state.milestones.items()
                      if isinstance(e, dict) and e.get("done") == "gone" and e.get("unreported"))
        lines = [f"「{state.milestones[k].get('title') or state.milestones[k].get('video')}」が"
                 f" {stamp(parse_time(state.milestones[k].get('gone_since')) or datetime.now(timezone.utc))} から"
                 f"見つからない（削除・非公開の可能性）ため、再生回数の確認をやめました。"
                 f"{render.format_count(goal_of(state.milestones[k]) or 0)}回の節目は通知しませんでした"
                 for k in keys]
        return keys, "／".join(lines) or None

    def _refresh(self, entry: dict) -> None:
        """Just reached: the title and thumbnail as the watch page shows them now (kept as
        registered when it cannot be read)."""
        info = self.pages.get(entry["video"]) or self.yt.fetch_video_info(
            VideoRef(entry["video"], title=entry.get("title")))
        if not info.gone and info.from_watch_page:
            entry.update(describe(info))

    @staticmethod
    def payload(entry: dict, meta: ChannelMeta | None, channel_id: str | None = None) -> dict:
        hit = _pair(entry.get("hit")) or _pair(entry.get("last")) or (0, 0)
        meta = meta_for(entry, meta, channel_id)
        return render.milestone_payload(
            entry["video"], entry.get("title") or entry["video"], goal_of(entry), hit[1],
            datetime.fromtimestamp(hit[0], timezone.utc), entry.get("thumb"),
            parse_time(entry.get("published")), meta)

    def forecast_notice(self, state, meta: ChannelMeta | None) -> Notice | None:
        """Once a JST day, with the first run from FORECAST_HOUR on that has a forecast to give:
        the forecast of each waiting entry that has one (the nearest their goal first)."""
        local = self.now.astimezone(JST)
        today = local.date().isoformat()
        if local.hour < FORECAST_HOUR:
            return None
        if any(isinstance(e, dict) and e.get("fc") == today for e in state.milestones.values()):
            return None  # today's went out (an entry registered since waits for tomorrow's)
        entries = sorted((e for e in state.milestones.values()
                          if waiting(e) and not due(e) and forecast(e, self.now) is not None),
                         key=lambda e: goal_of(e) - ((_pair(e.get("last")) or (0, 0))[1]))
        if not entries:
            return None
        if len(entries) > MAX_FORECASTS:
            log.info("forecast: %d entries; only the %d nearest their goal are shown",
                     len(entries), MAX_FORECASTS)
        channel_id = getattr(self.yt, "channel_id", None)
        shown = [(e, forecast_text(e, self.now), meta_for(e, meta, channel_id)) for e in entries[:MAX_FORECASTS]]
        return Notice(f"forecast@{today}", render.forecast_payload(shown, self.now), self.now)

"""`milestone`: announce when a video passes a view count (e.g. 200万), with a daily forecast.

Registered videos go into state.milestones (see milestones.py); every full run reads their
counts (with YOUTUBE_API_KEY one YouTube Data API call, else their watch pages) and sends one
"🎉 200万回再生を突破しました" to the destinations taking "milestone" notices, and once a day the
forecast of when each one gets there to the destinations taking "forecast" notices.
"""

from __future__ import annotations

from datetime import datetime, timezone

from . import destinations as dests
from .config import Config, ConfigError
from .control_cli import CMD, _client, _store
from .milestones import (FORECAST_HOUR, JST, NOT_READABLE_KINDS, _pair, default_goal, describe, due,
                         forecast_text, goal_of, parse_goal, readings, record, waiting)
from .notifier import outdated_runners
from .render import format_count
from .state import next_reg, now_iso
from .watch_cli import video_id_of
from .youtube import VideoRef, YouTubeClient, YouTubeError

STATUS = {None: "待機中", "announced": "通知済み", "removed": "登録を外した",
          "gone": "動画が見つからなくなった（削除・非公開の可能性）"}


def _goal(text: str | None) -> int | None:
    if not text:
        return None
    try:
        return parse_goal(text)
    except ValueError:
        raise ConfigError(f"--views は 200万 や 2000000 のように書いてください: {text}") from None


def _at(ts: int) -> str:
    return datetime.fromtimestamp(ts, JST).strftime("%m/%d %H:%M")


def _takers(cfg: Config, state, kind: str) -> list[str]:
    return [d.name for d in dests.resolve(cfg, state) if d.wants(kind)]


def cmd_add(cfg: Config, targets: list[str], views: str | None) -> int:
    goal_given = _goal(views)
    ids = list(dict.fromkeys(video_id_of(t) for t in targets))
    yt = YouTubeClient(cfg.youtube_channel_id, api_key=cfg.youtube_api_key)
    counts: dict[str, int] = {}
    if yt.api_key:
        try:
            counts = yt.fetch_view_counts(ids)
        except YouTubeError as exc:
            print(f"⚠️  YouTube Data API で再生回数を読めませんでした（{exc}）。視聴ページの数を使います。")
    discord = _client(cfg)
    store = _store(cfg, discord)
    state = store.load()
    now = datetime.now(timezone.utc)
    added: list[tuple[str, str, int, int]] = []
    failed = 0
    for video_id in ids:
        info = yt.fetch_video_info(VideoRef(video_id))
        if info.gone:
            print(f"⚠️  [!!] 動画が見つかりません（削除・非公開の可能性）: {video_id}")
            failed += 1
            continue
        if not info.from_watch_page:
            print(f"⚠️  [!!] 視聴ページを読めませんでした（{video_id}）。少し待ってもう一度実行してください。")
            failed += 1
            continue
        if info.kind in NOT_READABLE_KINDS:
            print(f"⚠️  [!!] 配信中・配信予定・プレミア公開前は登録できません（終わってから登録してください）: {info.title}")
            failed += 1
            continue
        count = counts.get(video_id, info.views)
        if count is None:
            print(f"⚠️  [!!] 再生回数を読めませんでした: {info.title}")
            failed += 1
            continue
        goal = goal_given or default_goal(count)
        if count >= goal:
            print(f"⚠️  [!!] もう {format_count(goal)}回を超えています（いま {count:,} 回）: {info.title}")
            failed += 1
            continue
        key = f"{video_id}@{goal}"
        old = state.milestones.get(key) or {}
        if old.get("done") == "announced":
            print(f"この節目（{format_count(goal)}回）はもう通知済みです: {info.title}")
            continue
        if waiting(old):
            print(f"もう登録してあります（{format_count(goal)}回、いま {count:,} 回）: {info.title}")
            continue
        # The readings another goal of this video gathered: the forecast starts from them.
        donors = [e for e in state.milestones.values() if e.get("video") == video_id and readings(e)]
        donor = max(donors, key=lambda e: readings(e)[-1][0]) if donors else {}
        # A new "reg" wins over an older copy on merge (also over an earlier --remove).
        entry = {"video": video_id, "goal": goal, "reg": next_reg(old), "done": None, "at": now.isoformat(),
                 **describe(info), "points": [list(p) for p in readings(donor)]}
        record(entry, int(now.timestamp()), count)
        state.milestones[key] = entry
        added.append((key, info.title, count, goal))
    if not added:
        return 1 if failed else 0
    store.save(state)
    saved = store.load()
    lost = [title for key, title, _, _ in added if not waiting(saved.milestones.get(key) or {})]
    if lost:
        print("❌ [NG] 保存できませんでした（同時に Bot が状態を書き換えた可能性）。もう一度実行してください: "
              + "、".join(lost))
        return 1
    for _, title, count, goal in added:
        print(f"✅ 登録しました: {title}")
        print(f"   いま {count:,} 回。{format_count(goal)}回を超えたら「🎉 {format_count(goal)}回再生を突破しました」"
              f"を送ります（あと {goal - count:,} 回）。")
    print("   確認: Bot を動かす PC の .env に YOUTUBE_API_KEY があれば、5 分ごとに YouTube Data API でまとめて"
          "読みます（1 日 288 ユニット）。無ければ視聴ページで読みます（届きそうになるまでは最長 1 時間おき）。")
    takers = _takers(cfg, saved, "milestone")
    if takers:
        print(f"   送り先: {', '.join(takers)}")
    else:
        print("⚠️  [!!] milestone を受け取る送り先がありません。届いても、受け取る送り先ができるまで保留します。")
    others = [d.name for d in dests.resolve(cfg, saved) if d.enabled and d.name not in takers]
    if others:
        print(f"   送らない送り先: {', '.join(others)}（--kinds に milestone が無い。送るには dest add でその送り先の "
              "--kinds に milestone を足す）")
    forecasters = _takers(cfg, saved, "milestone_forecast")
    if forecasters:
        print(f"   予想: 毎日 {FORECAST_HOUR} 時の確認で、{', '.join(forecasters)} に通知音なしで送ります"
              "（記録が 3 時間分たまってから）。")
    else:
        print(f"   予想: forecast を受け取る送り先がないので送りません（{CMD} milestone --list で見られます）。")
    if old_runners := outdated_runners(saved, "milestones"):
        print(f"⚠️  [!!] {', '.join(old_runners)} の PC が古い版のため、まだ再生回数を確かめません。"
              "Windows は git pull → install.ps1 で更新してください。")
    print(f"   取り消す: {CMD} milestone --remove <動画の URL か ID>")
    return 1 if failed else 0


def cmd_list(cfg: Config) -> int:
    state = _store(cfg, _client(cfg)).load()
    now = datetime.now(timezone.utc)
    entries = sorted(state.milestones.items(),
                     key=lambda kv: (bool(kv[1].get("done")), str(kv[1].get("video")), goal_of(kv[1]) or 0))
    if not entries:
        print("milestone で登録した動画はありません。")
        return 0
    for _, entry in entries:
        goal = goal_of(entry) or 0
        status = "到達・通知待ち" if due(entry) else STATUS.get(entry.get("done"), str(entry.get("done")))
        print(f"{entry.get('video')}  {format_count(goal)}回  {status}  {entry.get('title') or ''}")
        last, hit = _pair(entry.get("last")), _pair(entry.get("hit"))
        if hit and (due(entry) or entry.get("done") == "announced"):
            print(f"   {_at(hit[0])} に {hit[1]:,} 回で到達を確認"
                  + ("（受け取る送り先が無いと、できるまで保留します）" if due(entry) else ""))
        elif waiting(entry) and last:
            print(f"   いま {last[1]:,} 回（{_at(last[0])} 時点）・あと {max(0, goal - last[1]):,} 回")
            for line in forecast_text(entry, now).replace("**", "").splitlines():
                print(f"   {line}")
    return 0


def cmd_remove(cfg: Config, target: str, views: str | None) -> int:
    video_id = video_id_of(target)
    goal = _goal(views)
    store = _store(cfg, _client(cfg))
    state = store.load()
    keys = [k for k, e in state.milestones.items()
            if e.get("video") == video_id and waiting(e) and (goal is None or goal_of(e) == goal)]
    if not keys:
        print(f"待機中の登録はありません: {video_id}")
        return 1
    for key in keys:
        # Settled rather than deleted: a runner saving its older copy merges entries back in. A
        # new "reg" makes the removal win over that copy (and a later registration win over it).
        entry = state.milestones[key]
        state.milestones[key] = {**entry, "done": "removed", "at": now_iso(), "reg": next_reg(entry)}
        state.milestones[key].pop("next", None)
    store.save(state)
    for key in keys:
        entry = state.milestones[key]
        print(f"✅ 登録を外しました: {entry.get('title') or video_id}（{format_count(goal_of(entry) or 0)}回）")
    return 0

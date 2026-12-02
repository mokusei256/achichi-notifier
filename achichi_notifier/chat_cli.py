"""`chat`: keep this channel's messages from a stream's live chat (e.g. the free chat).

Registered chats are read every full run (see chat.py). What is kept stays in the state
(`chat --log` shows it); what a run keeps is also sent to the destinations that take the "chat"
kind (main, and every `dest add` one unless its --kinds leaves chat out). What the chat shows
when it is registered is kept without being sent.
"""

from __future__ import annotations

from datetime import datetime, timezone

from . import destinations as dests
from . import render
from .chat import DUE, SLOW_AFTER, ChatWatch, LIVE_KINDS, active
from .config import Config
from .control_cli import CMD, _client, _store
from .state import as_int, next_reg, now_iso, parse_time
from .watch_cli import video_id_of
from .youtube import ChatUnavailable, VideoRef, YouTubeClient, YouTubeError

STATUS = {None: "読み取り中", "removed": "登録を外した", "ended": "配信が終わったので読むのをやめた",
          "gone": "配信が削除されたか非公開になったので読むのをやめた"}
KINDS = render.CHAT_KIND_LABELS


def _when(value: str | None) -> str:
    t = parse_time(value)
    return t.astimezone().strftime("%m/%d %H:%M") if t else "—"


def _line(entry: dict) -> str:
    kind = KINDS.get(entry.get("kind"), entry.get("kind") or "?")
    if entry.get("pinned"):
        kind += "・固定"
    text = " ".join(str(entry.get("text") or "").split())
    waiting = "  ⏳Discord への送信待ち" if entry.get("notice") == DUE else ""
    return f"{_when(entry.get('at'))}  [{kind}] {entry.get('author') or '?'}: {text}{waiting}"


def _chat_targets(cfg: Config, state) -> list[str]:
    """'name (channel id)' of each destination that takes the chat notices."""
    out = []
    for dest in dests.resolve(cfg, state):
        channel = dest.channel_for("chat") if dest.wants("chat") else None
        if channel:
            out.append(f"「{dest.name}」（チャンネル {channel}）")
    return out


def cmd_add(cfg: Config, target: str) -> int:
    video_id = video_id_of(target)
    yt = YouTubeClient(cfg.youtube_channel_id)
    info = yt.fetch_video_info(VideoRef(video_id))
    if info.gone:
        print(f"⚠️  [!!] この動画は削除されたか非公開です（{video_id}）。")
        return 1
    if not info.from_watch_page:
        print(f"⚠️  [!!] 視聴ページを読めませんでした（{video_id}）。少し待ってもう一度実行してください。")
        return 1
    if info.kind not in LIVE_KINDS:
        print(f"⚠️  [!!] 配信予定か配信中の枠ではないので登録しませんでした（種類: {info.kind}）: {info.title}")
        return 1
    try:
        page = yt.fetch_chat(video_id)
    except ChatUnavailable as exc:
        print(f"⚠️  [!!] この配信のチャットを読めません（{exc}）: {info.title}")
        return 1
    except YouTubeError as exc:
        print(f"⚠️  [!!] チャットを読めませんでした（{exc}）。少し待ってもう一度実行してください。")
        return 1
    store = _store(cfg, _client(cfg))
    state = store.load()
    old = state.chats.get(video_id) or {}
    entry = {
        **({} if old.get("done") else old),  # keeps upto/ok of a registration still running
        "title": info.title[:120], "channel": info.channel_title,
        "own": bool(info.channel_id) and info.channel_id == cfg.youtube_channel_id,
        "reg": next_reg(old), "done": None, "at": now_iso(),
    }
    state.chats[video_id] = entry
    watch = ChatWatch(yt, datetime.now(timezone.utc), cfg.youtube_channel_id)
    kept = watch.read(state, video_id, entry, page=page)
    store.save(state)
    print(f"✅ 登録しました: {info.title}（{info.channel_title or 'チャンネル不明'}）")
    print("   5 分ごとの確認のたびにこのチャットを読み、このチャンネルの書き込み"
          f"{'と固定メッセージ' if entry['own'] else '（このチャンネルが固定したものも）'}を記録します。")
    targets = _chat_targets(cfg, state)
    if targets:
        print(f"   新しく記録したものは Discord の送り先{'、'.join(targets)}に送ります"
              "（いまチャット欄に見えているものは送りません）。")
    else:
        print("   チャットを受け取る送り先がないので Discord には送りません"
              f"（送るには: {CMD} dest add <名前> --channel <チャンネルID> --kinds chat）。")
    visible = [state.chat_log[k] for k in watch.visible if k in state.chat_log]
    if visible:
        print(f"   いまチャット欄に見える {len(visible)} 件を記録しました（うち新しく記録: {len(kept)} 件）:")
        for e in sorted(visible, key=lambda e: str(e.get("at") or ""))[-10:]:
            print("     " + _line(e))
    else:
        print("   いまチャット欄に見えている範囲には、記録するものはありません。")
    print(f"   記録を見る: {CMD} chat --log    取り消す: {CMD} chat --remove {video_id}")
    return 0


def cmd_list(cfg: Config) -> int:
    state = _store(cfg, _client(cfg)).load()
    if not state.chats:
        print("chat で登録したチャットはありません。")
        return 0
    counts: dict[str, int] = {}
    for e in state.chat_log.values():
        counts[e.get("video")] = counts.get(e.get("video"), 0) + 1
    for video_id, entry in sorted(state.chats.items(), key=lambda kv: str(kv[1].get("at") or "")):
        status = STATUS.get(entry.get("done"), entry.get("done"))
        print(f"{video_id}  {status}  {entry.get('title') or ''}（{entry.get('channel') or '?'}）")
        print(f"    最後に読めた: {_when(entry.get('ok'))}  記録: {counts.get(video_id, 0)} 件"
              + (f"  取りこぼしの可能性: {as_int(entry.get('gaps'))} 回（最後 {_when(entry.get('gap'))}）"
                 if entry.get("gaps") else ""))
        if entry.get("problem") and not entry.get("done"):
            failing = parse_time(entry.get("failing_since"))
            slow = failing is not None and datetime.now(timezone.utc) - failing >= SLOW_AFTER
            print(f"    ⚠️ 読めていません（{_when(entry.get('failing_since'))} から {as_int(entry.get('fails'))} 回続けて"
                  f"{'。いまは 1 時間に 1 回だけ試しています' if slow else ''}）: {entry['problem']}")
            if entry.get("gone_since"):
                print(f"    ⚠️ 視聴ページでは削除か非公開になっています（{_when(entry.get('gone_since'))} から。"
                      "24 時間続くと読むのをやめます）")
    if not active(state):
        print(f"読み取り中のチャットはありません（登録: {CMD} chat <URL>）。")
    return 0


def cmd_log(cfg: Config, limit: int = 20, target: str | None = None) -> int:
    state = _store(cfg, _client(cfg)).load()
    video_id = video_id_of(target) if target else None
    entries = [e for e in state.chat_log.values() if video_id is None or e.get("video") == video_id]
    if not entries:
        print("記録したチャットの書き込みはまだありません。")
        return 0
    entries.sort(key=lambda e: str(e.get("at") or e.get("seen") or ""))
    shown = entries[-limit:] if limit > 0 else entries
    if len(shown) < len(entries):
        print(f"（全 {len(entries)} 件のうち新しい {len(shown)} 件。すべて: --limit 0）")
    current = None
    for e in shown:
        if e.get("video") != current:
            current = e.get("video")
            title = (state.chats.get(current) or {}).get("title") or ""
            print(f"■ {current} {title}")
        print("  " + _line(e))
    return 0


def cmd_remove(cfg: Config, target: str) -> int:
    video_id = video_id_of(target)
    store = _store(cfg, _client(cfg))
    state = store.load()
    entry = state.chats.get(video_id)
    if not entry:
        print(f"chat で登録したチャットではありません: {video_id}")
        return 1
    if entry.get("done"):
        print(f"すでに読んでいません（{STATUS.get(entry.get('done'), entry.get('done'))}）。")
        return 0
    # Settled rather than deleted: a runner saving its older copy merges entries back in. A new
    # "reg" makes the removal win over that copy (and a later `chat` wins over the removal).
    state.chats[video_id] = {**entry, "done": "removed", "at": now_iso(), "reg": next_reg(entry)}
    store.save(state)
    print(f"✅ 登録を外しました: {entry.get('title') or video_id}（記録した書き込みは残ります）")
    return 0

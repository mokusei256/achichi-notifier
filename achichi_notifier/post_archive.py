"""A local copy of each members-only post's content, kept only on the runner that reads it.

The shared state (a Discord message) and every notice keep no members-only content: post_edits.py
remembers keyed hashes only, so an edit notice can say which part of a post changed but not how.
For the runner's owner, who is a member and can read the posts anyway, this keeps the versions of
each members-only post of the member view in a file next to .env (POST_ARCHIVE_FILE: the app
folder on Windows, which is neither synced nor shared), and `achichi_notifier post-edits` prints
what changed between them. Nothing of it goes to Discord, the shared state or the log.

A post's first version is saved when the post is first seen. A later version is saved once the
same new content was seen twice (a passing glitch, e.g. an attachment that did not come through
once, is not saved), stamped with the run that first saw it and the last run that saw the
version before, so the edit happened between those two. Each version carries the post_edits
version id, which is the "-<id>" at the end of an edit notice's link (#edit-<n>-<id>).
"""

from __future__ import annotations

import difflib
import json
import logging
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

from . import post_edits
from .state import parse_time
from .youtube import Post

log = logging.getLogger(__name__)

KEEP_DAYS = 30  # posts not seen in the member view for this long are forgotten
MAX_POSTS = 300
MAX_VERSIONS = 20  # per post (the oldest are dropped)


# --------------------------------------------------------------------------- the file


def _stamp(value) -> bool:
    when = parse_time(value) if isinstance(value, str) else None
    return when is not None and when.tzinfo is not None


def _is_version(v) -> bool:
    return (isinstance(v, dict) and _stamp(v.get("at"))
            and all(isinstance(v.get(k, ""), str) for k in ("t", "i", "image_url", "v", "ver", "age"))
            and (v.get("after") is None or _stamp(v["after"]))
            and isinstance(v.get("p", []), list) and all(isinstance(c, str) for c in v.get("p", [])))


def _is_entry(e) -> bool:
    return (isinstance(e, dict) and _stamp(e.get("seen"))
            and isinstance(e.get("versions"), list) and all(_is_version(v) for v in e["versions"])
            and ("pending" not in e or _is_version(e["pending"]))
            and (e.get("last_same") is None or _stamp(e["last_same"]))
            and type(e.get("dropped", 0)) is int and e.get("dropped", 0) >= 0)


def load(path: Path) -> dict:
    """The archive, or an empty one. A file that is not an archive as this module writes it is
    moved aside (never deleted: it may still hold versions) and a new one is started."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"posts": {}}
    except (ValueError, UnicodeDecodeError, RecursionError):
        data = None
    if (isinstance(data, dict) and isinstance(data.get("posts"), dict)
            and all(isinstance(pid, str) and _is_entry(e) for pid, e in data["posts"].items())):
        return data
    aside = path.with_name(path.name + ".broken")
    os.replace(path, aside)
    log.warning("the local members-only post archive could not be read; moved it to %s and "
                "started a new one", aside.name)
    return {"posts": {}}


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # owner only (POSIX)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# --------------------------------------------------------------------------- recording


def _content(post: Post) -> dict:
    return {"t": post.text, "i": post_edits._image(post.image_url), "image_url": post.image_url or "",
            "p": list(post.poll_choices), "v": post.video_id or ""}


def _changed(a: dict, b: dict) -> list[str]:
    """The labels of the parts that differ, compared the way post_edits compares (text without
    surrounding space, image without host and size)."""
    def norm(d: dict) -> dict:
        return {"t": (d.get("t") or "").strip(), "i": d.get("i") or "", "p": list(d.get("p") or []),
                "v": d.get("v") or ""}
    x, y = norm(a), norm(b)
    return [label for key, label in post_edits.PARTS.items() if x[key] != y[key]]


def _same(a: dict, b: dict) -> bool:
    return not _changed(a, b)


def record(path: Path, posts: list[Post], now: datetime, key: bytes) -> None:
    """Save the content of this run's members-only posts (see the module docstring)."""
    data = load(path)
    stamp = now.replace(microsecond=0).isoformat()
    archive = data["posts"]
    for post in posts:
        if not post.text and not post.image_url and not post.poll_choices and not post.video_id:
            continue  # a locked teaser: no content in this view
        content = _content(post)
        entry = archive.setdefault(post.post_id, {"versions": []})
        versions = entry["versions"]
        entry["seen"] = stamp
        version = {**content, "ver": post_edits.version(post_edits.parts(post, key)),
                   "age": post.published_text or ""}
        if not versions:
            versions.append({**version, "at": stamp})
            entry["last_same"] = stamp
            continue
        if _same(versions[-1], content):
            entry.pop("pending", None)
            entry["last_same"] = stamp  # the last run that saw the latest version
            continue
        pending = entry.get("pending")
        if pending is not None and _same(pending, content):
            versions.append({**version, "at": pending["at"], "after": pending.get("after")})
            if len(versions) > MAX_VERSIONS:
                entry["dropped"] = entry.get("dropped", 0) + len(versions) - MAX_VERSIONS
                del versions[:-MAX_VERSIONS]
            entry.pop("pending", None)
            entry["last_same"] = stamp
        else:
            # Not "the run before": that run may have seen a glitch or another new version.
            entry["pending"] = {**version, "at": stamp, "after": entry.get("last_same")}
    cutoff = now - timedelta(days=KEEP_DAYS)
    kept = sorted(((pid, e) for pid, e in archive.items()
                   if (seen := parse_time(e.get("seen"))) is not None and seen >= cutoff),
                  key=lambda item: item[1].get("seen") or "", reverse=True)[:MAX_POSTS]
    data["posts"] = dict(kept)
    _save(path, data)


# --------------------------------------------------------------------------- showing


def post_id_of(text: str) -> tuple[str, str | None]:
    """A post's id (from a link, an edit notice's link or the id itself) and the version id
    an edit notice's link names, if any."""
    match = re.search(r"/post/([\w-]+)", text)
    post_id = match.group(1) if match else text.split("#")[0].strip()
    fragment = re.search(r"#edit-\d+-([0-9a-f]+)", text)
    return post_id, fragment.group(1) if fragment else None


def _when(value: str | None) -> str:
    when = parse_time(value)
    return when.astimezone().strftime("%m/%d %H:%M") if when else "?"


def _inline(old: str, new: str) -> str:
    """One line with the removed parts as [-…-] and the added ones as {+…+}."""
    out = []
    for op, a1, a2, b1, b2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if op == "equal":
            out.append(old[a1:a2])
        if op in ("delete", "replace"):
            out.append(f"[-{old[a1:a2]}-]")
        if op in ("insert", "replace"):
            out.append(f"{{+{new[b1:b2]}+}}")
    return "".join(out)


SIMILAR = 0.4  # a removed and an added line this alike are shown as one rewritten line


def _rewritten(old_lines: list[str], new_lines: list[str]) -> list[str]:
    """A block of removed and added lines: each removed line is paired, in order, with the next
    added line that is alike enough (shown once, "~ "); the rest stay "- " and "+ "."""
    out: list[str] = []
    j = 0
    for line in old_lines:
        match = next((k for k in range(j, len(new_lines)) if difflib.SequenceMatcher(
            None, line, new_lines[k], autojunk=False).ratio() >= SIMILAR), None)
        if match is None:
            out.append(f"- {line}")
            continue
        out += [f"+ {added}" for added in new_lines[j:match]]
        out.append(f"~ {_inline(line, new_lines[match])}")
        j = match + 1
    return out + [f"+ {added}" for added in new_lines[j:]]


def text_changes(old: str, new: str) -> list[str]:
    """The changed lines of a post's text: a rewritten line once with its changes marked inline,
    removed lines with "- ", added ones with "+ ", and the line before and after as context."""
    a, b = old.strip().splitlines(), new.strip().splitlines()
    lines: list[str] = []
    for group in difflib.SequenceMatcher(None, a, b, autojunk=False).get_grouped_opcodes(1):
        if lines:
            lines.append("  …")
        for op, a1, a2, b1, b2 in group:
            if op == "equal":
                lines += [f"  {line}" for line in a[a1:a2]]
            else:
                lines += _rewritten(a[a1:a2], b[b1:b2])
    return lines


def describe(old: dict, new: dict) -> list[str]:
    """What changed from one saved version to the next, part by part."""
    lines = []
    if (old.get("t") or "").strip() != (new.get("t") or "").strip():
        lines.append("【本文】（~ は書き換えた行で、[-消した部分-] {+足した部分+}。- は消した行、+ は足した行）")
        lines += text_changes(old.get("t") or "", new.get("t") or "")
    if old.get("i") != new.get("i"):
        lines.append(f"【画像】{old.get('image_url') or 'なし'} → {new.get('image_url') or 'なし'}")
    if list(old.get("p") or []) != list(new.get("p") or []):
        lines.append(f"【アンケート】{' / '.join(old.get('p') or []) or 'なし'} → "
                     f"{' / '.join(new.get('p') or []) or 'なし'}")
    if (old.get("v") or "") != (new.get("v") or ""):
        def link(v):
            return f"https://youtu.be/{v}" if v else "なし"
        lines.append(f"【添付動画】{link(old.get('v'))} → {link(new.get('v'))}")
    return lines or ["（比べられる部分に違いはありません）"]


def show(path: Path, target: str | None = None) -> int:
    """Print the saved changes: of one post (its link, an edit notice's link or its id), or a
    list of the posts that have changed."""
    if not path.exists():
        print(f"この PC にはメン限投稿の記録がありません（{path}）。Bot を動かしている PC で、その PC の "
              ".env を --env-file に指定して実行してください。Windows では:\n"
              '& "$env:LOCALAPPDATA\\achichi-notifier\\venv\\Scripts\\python.exe" -m achichi_notifier '
              '--env-file "$env:LOCALAPPDATA\\achichi-notifier\\.env" post-edits <通知のリンク>')
        return 1
    archive = load(path)["posts"]
    print("※ メン限投稿の内容です。この PC だけの記録で、Discord には送りません。")
    if not target:
        changed = sorted(((pid, e) for pid, e in archive.items() if len(e.get("versions") or []) > 1),
                         key=lambda item: item[1]["versions"][-1].get("at") or "", reverse=True)
        if not changed:
            print(f"記録した {len(archive)} 件のメン限投稿に、記録を始めてからの変更はまだありません。")
            return 0
        for pid, entry in changed:
            versions = entry["versions"]
            parts = _changed(versions[-2], versions[-1])
            print(f"{_when(versions[-1].get('at'))}  https://www.youtube.com/post/{pid}  "
                  f"変更 {len(versions) - 1 + entry.get('dropped', 0)} 回（直近: {'・'.join(parts) or '?'}）")
        print("詳しく見る: post-edits <リンク>")
        return 0
    post_id, ver = post_id_of(target)
    entry = archive.get(post_id)
    if not entry:
        print(f"https://www.youtube.com/post/{post_id} は記録にありません（記録を始める前の投稿か、"
              "ログイン状態の投稿タブの 1 ページ目に出なかった投稿です）。")
        return 1
    versions = entry["versions"]
    dropped = entry.get("dropped", 0)  # the oldest versions over MAX_VERSIONS
    print(f"https://www.youtube.com/post/{post_id}（記録した版 {len(versions)} 個"
          f"{f'、古い {dropped} 個は消しました' if dropped else ''}）")
    steps = list(range(1, len(versions)))
    if ver:
        steps = [i for i in steps if versions[i].get("ver") == ver]
        if not steps:
            first = ""
            if versions and versions[0].get("ver") == ver:
                first = (f" 古い版は 1 投稿 {MAX_VERSIONS} 個までしか残さないため、消えています。" if dropped
                         else " 記録を始めたときにはもうこの版でした。")
            print(f"この通知の版の前の版は記録にありません。{first}")
            return 1
        if len(steps) > 1:  # the post went back to an earlier version and then to this one again
            print(f"この版には {len(steps)} 回なっています（{'・'.join(_when(versions[i]['at']) for i in steps)}）。"
                  "最後に変わったときの分を表示します。")
            steps = steps[-1:]
    if not steps:
        print("記録を始めてから、この投稿は変わっていません。")
        return 0
    for i in steps:
        old, new = versions[i - 1], versions[i]
        after = f"{_when(new.get('after'))}〜" if new.get("after") else ""
        print(f"\n■ {after}{_when(new['at'])} のあいだに変更（版 {i + dropped} → {i + 1 + dropped}"
              f"{'、YouTube の表示は「' + new['age'] + '」' if new.get('age') else ''}）")
        for line in describe(old, new):
            print(line)
    return 0

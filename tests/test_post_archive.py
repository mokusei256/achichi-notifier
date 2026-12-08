import json
import logging
import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from achichi_notifier import notifier, post_archive, post_edits
from achichi_notifier.config import Config

from test_notifier import FakeDiscordClient, FakeYouTube, _cfg, fake_youtube  # noqa: F401
from test_post_edits import KEY, MARK, SECRET, _member, _view, wired  # noqa: F401

T0 = datetime(2026, 12, 8, 4, 0, tzinfo=timezone.utc)
MIN = timedelta(minutes=5)
NOTICE = "https://www.youtube.com/post/UgkxMEMBER1#edit-1-{ver}"


def _rec(path, *posts, at):
    post_archive.record(path, list(posts), at, KEY)


def _versions(path, post_id="UgkxMEMBER1"):
    return json.loads(path.read_text(encoding="utf-8"))["posts"][post_id]["versions"]


def _ver(post):
    return post_edits.version(post_edits.parts(post, KEY))


def test_the_first_sighting_is_kept_and_a_change_seen_twice_becomes_a_version(tmp_path):
    path = tmp_path / "copy.json"
    _rec(path, _member(), at=T0)
    edited = _member(text="新しい", age=MARK)
    _rec(path, edited, at=T0 + MIN)
    assert len(_versions(path)) == 1  # seen once: maybe a passing glitch
    _rec(path, edited, at=T0 + 2 * MIN)
    first, second = _versions(path)
    assert first["t"] == SECRET and second["t"] == "新しい" and second["age"] == MARK
    assert second["at"] == (T0 + MIN).isoformat() and second["after"] == T0.isoformat()  # edited in between
    assert second["ver"] == _ver(edited)  # the "-<id>" of the edit notice's link


def test_a_change_seen_in_one_run_only_is_not_kept(tmp_path):
    path = tmp_path / "copy.json"
    _rec(path, _member(video_id="vid00000001"), at=T0)
    _rec(path, _member(), at=T0 + MIN)  # the attachment did not come through once
    _rec(path, _member(video_id="vid00000001"), at=T0 + 2 * MIN)
    _rec(path, _member(video_id="vid00000001"), at=T0 + 3 * MIN)
    assert len(_versions(path)) == 1


def test_an_edit_notice_link_shows_how_the_text_changed(tmp_path, capsys):
    path = tmp_path / "copy.json"
    before = _member(text="一行目\n二行目は元のまま\n三行目\n四\n五\n六")
    after = _member(text="一行目\n二行目は書き直した\n三行目\n四\n五\n六\n七行目を足した", age=MARK)
    _rec(path, before, at=T0)
    _rec(path, after, at=T0 + MIN)
    _rec(path, after, at=T0 + 2 * MIN)
    assert post_archive.show(path, NOTICE.format(ver=_ver(after))) == 0
    out = capsys.readouterr().out
    assert "Discord には送りません" in out and "【本文】" in out
    assert "~ 二行目は[-元のまま-]{+書き直した+}" in out
    assert "+ 七行目を足した" in out and "  一行目" in out and "  六" in out
    assert "  四" not in out  # far from any change: left out
    assert post_archive.show(path, NOTICE.format(ver="0123456789")) == 1  # a version never seen before
    assert "前の版は記録にありません" in capsys.readouterr().out


def test_other_parts_are_named_with_before_and_after():
    old = {"t": "x", "i": "/a", "image_url": "https://yt3.ggpht.com/a=s640", "p": ["はい", "いいえ"], "v": ""}
    new = {"t": "x", "i": "/b", "image_url": "https://yt3.ggpht.com/b=s640", "p": ["はい", "たぶん"], "v": "vid00000001"}
    lines = post_archive.describe(old, new)
    assert lines == ["【画像】https://yt3.ggpht.com/a=s640 → https://yt3.ggpht.com/b=s640",
                     "【アンケート】はい / いいえ → はい / たぶん",
                     "【添付動画】なし → https://youtu.be/vid00000001"]


def test_the_list_shows_changed_posts_and_a_missing_copy_is_said(tmp_path, capsys):
    path = tmp_path / "copy.json"
    assert post_archive.show(path) == 1
    assert "この PC にはメン限投稿の記録がありません" in capsys.readouterr().out
    _rec(path, _member(), _member("UgkxSTILL"), at=T0)
    for n in (1, 2):
        _rec(path, _member(text="新しい", age=MARK), _member("UgkxSTILL"), at=T0 + n * MIN)
    assert post_archive.show(path) == 0
    out = capsys.readouterr().out
    assert "https://www.youtube.com/post/UgkxMEMBER1" in out and "直近: 本文" in out
    assert "UgkxSTILL" not in out
    assert post_archive.show(path, "UgkxSTILL") == 0
    assert "変わっていません" in capsys.readouterr().out


def test_runs_keep_the_copy_on_this_pc_only(wired, tmp_path, caplog):  # noqa: F811
    cfg = replace(wired, post_archive_file=tmp_path / "app" / "member_post_versions.json")
    _view(_member())
    notifier.run(cfg, role="primary")
    _view(_member(text="新しい" + SECRET, age=MARK))
    with caplog.at_level(logging.DEBUG):
        notifier.run(cfg, role="primary")
        notifier.run(cfg, role="primary")
    versions = _versions(cfg.post_archive_file)
    assert [v["t"] for v in versions] == [SECRET, "新しい" + SECRET]
    assert SECRET not in (tmp_path / "state.json").read_text(encoding="utf-8")  # the shared state
    sent = [p for d in FakeDiscordClient.instances for _, p in d.sent]
    assert sent and SECRET not in json.dumps(sent, ensure_ascii=False)  # the edit notice is link-only
    assert SECRET not in caplog.text


def test_no_copy_without_a_file_or_in_github_actions(wired, tmp_path, monkeypatch):  # noqa: F811
    _view(_member())
    notifier.run(wired, role="primary")
    assert not list(tmp_path.rglob("member_post_versions*"))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    cfg = replace(wired, post_archive_file=tmp_path / "member_post_versions.json")
    notifier.run(cfg, role="primary")
    assert not cfg.post_archive_file.exists()


def test_a_copy_that_cannot_be_written_never_stops_a_run(wired, tmp_path, caplog):  # noqa: F811
    folder = tmp_path / "a folder"
    folder.mkdir()
    cfg = replace(wired, post_archive_file=folder)
    _view(_member())
    with caplog.at_level(logging.WARNING):
        assert notifier.run(cfg, role="primary") == 0
    assert "could not update the local members-only post archive" in caplog.text
    assert SECRET not in caplog.text


def test_an_unreadable_copy_is_set_aside_and_a_new_one_started(tmp_path, caplog):
    path = tmp_path / "copy.json"
    path.write_text("{ not json " + SECRET, encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        _rec(path, _member(), at=T0)
    assert (tmp_path / "copy.json.broken").read_text(encoding="utf-8").endswith(SECRET)
    assert len(_versions(path)) == 1 and SECRET not in caplog.text.replace("copy.json", "")


def test_old_posts_are_forgotten_and_versions_are_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(post_archive, "MAX_VERSIONS", 3)
    path = tmp_path / "copy.json"
    _rec(path, _member(), _member("UgkxGONE"), at=T0)
    later = T0 + timedelta(days=31)
    for n in range(5):
        for k in (0, 1):
            _rec(path, _member(text=f"版{n}"), at=later + (2 * n + k) * MIN)
    data = json.loads(path.read_text(encoding="utf-8"))["posts"]
    assert set(data) == {"UgkxMEMBER1"}  # not seen for 31 days: forgotten
    assert [v["t"] for v in data["UgkxMEMBER1"]["versions"]] == ["版2", "版3", "版4"]


def test_the_command_reads_the_copy_next_to_the_env_file(tmp_path, monkeypatch, capsys):
    from achichi_notifier import __main__ as cli
    monkeypatch.setenv("POST_ARCHIVE_FILE", "unset by the test")
    monkeypatch.delenv("POST_ARCHIVE_FILE")  # restored (to unset) after the test
    monkeypatch.setattr(Config, "from_env", classmethod(
        lambda c: _cfg(tmp_path, post_archive_file=Path(os.environ["POST_ARCHIVE_FILE"]))))
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    _rec(tmp_path / "member_post_versions.json", _member(), at=T0)
    assert cli.main(["--env-file", str(env), "post-edits", "UgkxMEMBER1"]) == 0
    assert "変わっていません" in capsys.readouterr().out


def test_an_archive_of_the_wrong_shape_is_set_aside(tmp_path):
    bad = [{"posts": {"UgkxMEMBER1": None}},
           {"posts": {"UgkxMEMBER1": {"seen": T0.isoformat(), "versions": "x"}}},
           {"posts": {"UgkxMEMBER1": {"seen": T0.isoformat(), "versions": [None]}}},
           {"posts": {"UgkxMEMBER1": {"seen": T0.isoformat(), "versions": [], "pending": []}}},
           {"posts": {"UgkxMEMBER1": {"seen": "2026-12-08T04:00:00", "versions": []}}},  # no zone
           {"posts": {"UgkxMEMBER1": {"seen": T0.isoformat(), "versions": [{"at": T0.isoformat(), "t": 1}]}}},
           {"posts": {"UgkxMEMBER1": {"seen": T0.isoformat(), "versions": [], "last_same": 5}}},
           {"posts": {"UgkxMEMBER1": {"seen": T0.isoformat(), "versions": [], "dropped": "2"}}},
           {"posts": []}, [], "[" * 100000]
    for n, content in enumerate(bad):
        path = tmp_path / f"copy{n}.json"
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        _rec(path, _member(), at=T0)
        assert len(_versions(path)) == 1, content
        assert (tmp_path / f"copy{n}.json.broken").exists()


def test_any_failure_of_the_copy_never_stops_a_run(wired, tmp_path, monkeypatch, caplog):  # noqa: F811
    def broken(*args):
        raise RuntimeError(SECRET)
    monkeypatch.setattr(post_archive, "record", broken)
    cfg = replace(wired, post_archive_file=tmp_path / "member_post_versions.json")
    _view(_member())
    notifier.run(cfg, role="primary")
    _view(_member(text="新しい", age=MARK))
    with caplog.at_level(logging.WARNING):
        assert notifier.run(cfg, role="primary") == 0
        assert notifier.run(cfg, role="primary") == 0  # an edit is sent once seen twice
    assert "could not update the local members-only post archive (RuntimeError)" in caplog.text
    assert SECRET not in caplog.text
    assert any(p for d in FakeDiscordClient.instances for _, p in d.sent)  # the edit notice still went out


def test_rewritten_lines_are_paired_with_the_line_they_came_from():
    old = "はじめに\n今日は配信をお休みします\nおわり"
    new = "はじめに\n急なお知らせです\n今日の配信はお休みします\nおわり"
    assert post_archive.text_changes(old, new) == [
        "  はじめに", "+ 急なお知らせです", "~ 今日[-は-]{+の+}配信[-を-]{+は+}お休みします", "  おわり"]
    assert post_archive.text_changes("あ\nまったく別の行\nい", "あ\n違う中身\nい") == [
        "  あ", "- まったく別の行", "+ 違う中身", "  い"]


def test_the_time_span_starts_when_the_old_version_was_last_seen(tmp_path):
    path = tmp_path / "copy.json"
    _rec(path, _member(), at=T0)
    _rec(path, _member(), at=T0 + MIN)
    _rec(path, _member(video_id="vid00000001"), at=T0 + 2 * MIN)  # a glitch
    _rec(path, _member(text="二回目"), at=T0 + 3 * MIN)            # first edit, seen once
    _rec(path, _member(text="三回目"), at=T0 + 4 * MIN)            # edited again at once
    _rec(path, _member(text="三回目"), at=T0 + 5 * MIN)
    first, second = _versions(path)
    assert second["t"] == "三回目" and second["after"] == (T0 + MIN).isoformat()
    assert second["at"] == (T0 + 4 * MIN).isoformat()


def test_a_returning_and_a_dropped_version_are_said(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(post_archive, "MAX_VERSIONS", 4)
    path = tmp_path / "copy.json"
    for n, text in enumerate(["A", "B", "A", "B"]):
        for k in (0, 1):
            _rec(path, _member(text=text), at=T0 + (2 * n + k) * MIN)
    a, b, c = (_ver(_member(text=t)) for t in "ABC")
    assert post_archive.show(path, NOTICE.format(ver=b)) == 0
    out = capsys.readouterr().out
    assert "この版には 2 回なっています" in out
    assert out.count("■") == 1 and "版 3 → 4" in out  # the last time only
    monkeypatch.setattr(post_archive, "MAX_VERSIONS", 2)
    for k in (0, 1):
        _rec(path, _member(text="C"), at=T0 + (8 + k) * MIN)
    assert [v["t"] for v in _versions(path)] == ["B", "C"]
    assert post_archive.show(path, NOTICE.format(ver=c)) == 0
    assert "古い 3 個は消しました" in (out := capsys.readouterr().out) and "版 4 → 5" in out
    assert post_archive.show(path, NOTICE.format(ver=b)) == 1
    assert "1 投稿 2 個までしか残さない" in capsys.readouterr().out
    assert post_archive.show(path, NOTICE.format(ver=a)) == 1
    assert "残さない" not in capsys.readouterr().out

import json
import logging
from datetime import datetime, timezone

from achichi_notifier import dest_cli, notifier, post_edits, render
from achichi_notifier import destinations as dests
from achichi_notifier.state import FileStateStore, State

from test_destinations import Args, cli_env  # noqa: F401
from test_notifier import FakeDiscordClient, FakeYouTube, _state, fake_youtube  # noqa: F401
from test_post_edits import (FRIEND, KEY, MAIN, MARK, OWN, SECRET, _link, _member, _runs, _seeded,  # noqa: F401
                             _sent, _sent_to, _view, failing, wired)

BEFORE = "一行目の" + SECRET + "\n\n二行目\n三行目\n四行目"
AFTER = "一行目の" + SECRET + "\n\n二行目を直した\n三行目\n四行目\n五行目を足した"
WHERE = "5 行中 2 行目を書き換え、5 行目を追加"


def _hashes(text, post_id="UgkxMEMBER1"):
    post = _member(post_id, text=text)
    hashes = post_edits.parts(post, KEY)
    hashes["l"] = post_edits.line_hashes(post, KEY, hashes["t"])
    return hashes


def _where(old, new):
    return post_edits.text_where(_hashes(old), _hashes(new))


def _edit_lines_for(tmp_path, name="own"):
    store = FileStateStore(tmp_path / "state.json")
    state = store.load()
    state.destinations[name]["kinds"] = [*state.destinations[name]["kinds"], "edit_lines"]
    store.save(state)


def _forget_lines(tmp_path):
    """As left by the version before lines were kept."""
    store = FileStateStore(tmp_path / "state.json")
    state = store.load()
    del state.post_edits["UgkxMEMBER1"]["l"]
    store.save(state)


def _values():
    return {c: p["embeds"][0]["fields"][0]["value"] for c, p in _sent()}


def test_where_the_text_changed_is_said_by_line_numbers_only():
    assert _where("a\nb\nc", "a\nB\nc") == "3 行中 2 行目を書き換え"  # the new text's number of lines first
    assert _where("a\nb", "a\nb\nc\nd") == "4 行中 3〜4 行目を追加"
    assert _where("a\nb\nc", "b\nc") == "2 行中、先頭の 1 行を削除"
    assert _where("a\nb\nc\nd", "a\nd") == "2 行中 1 行目のあとの 2 行を削除"
    assert _where("a\nb\nc", "a\nb") == "2 行中、最後の 1 行を削除"
    assert _where("a\nb\nc", "a\nX\nY\nc") == "4 行中 2〜3 行目を書き換え（元は 1 行）"
    assert _where("a\nb", "x\ny\nz") == "全体を書き換え"
    assert _where("a\nb", "") == "すべての行を削除"
    assert _where("", "a") == "1 行中 1 行目を追加"
    assert _where("a\n\n\nb\nc", "a\nb\nC") == "3 行中 3 行目を書き換え"  # blank lines are not counted
    assert _where("a\n\nb", "  a\nb  \n\n") == "空行・空白だけ"
    spacer = "お知らせ\nㅤ\n明日20時から\n\u200b\nよろしく"  # lines that only look blank
    assert _where(spacer, spacer.replace("20", "21")) == "3 行中 2 行目を書き換え"
    assert _where(spacer, spacer.replace("\u200b\n", "").replace("\nㅤ\n", "\n \u2800\n")) == "空行・空白だけ"
    many = "\n".join(str(n) for n in range(1, 11))
    assert _where(many, many.replace("1\n", "x\n", 1).replace("3", "y").replace("5", "z")
                  .replace("7", "w").replace("9", "v")) == \
        "10 行中 1 行目を書き換え、3 行目を書き換え、5 行目を書き換え、ほか 2 か所"


def test_lines_of_another_text_or_none_kept_say_nothing():
    old, new = _hashes("a\nb"), _hashes("a\nc")
    assert post_edits.text_where({**old, "l": {**old["l"], "t": "0" * 12}}, new) is None  # left behind
    assert post_edits.text_where({k: v for k, v in old.items() if k != "l"}, new) is None
    assert post_edits.text_where(old, {k: v for k, v in new.items() if k != "l"}) is None
    long = _member(text="\n".join(f"行{n}" for n in range(post_edits.MAX_LINES + 1)))
    assert post_edits.line_hashes(long, KEY, "x") is None


def test_the_shared_state_keeps_keyed_line_hashes_only(wired, tmp_path):
    _view(_member(text=BEFORE))
    notifier.run(wired, role="primary")
    entry = _state(tmp_path)["post_edits"]["UgkxMEMBER1"]
    lines = entry["l"]
    assert lines["t"] == entry["t"] and len(lines["h"]) == 4  # the blank line is not kept
    unkeyed = post_edits.line_hashes(_member(text=BEFORE), post_edits.make_key(None), entry["t"])
    assert not set(lines["h"]) & set(unkeyed["h"])  # a guess needs the bot token
    assert SECRET not in json.dumps(entry, ensure_ascii=False) and "二行目" not in json.dumps(entry, ensure_ascii=False)


def test_only_a_destination_listing_edit_lines_gets_the_line_numbers(wired, tmp_path, caplog):
    _seeded(wired, tmp_path, _member(text=BEFORE))
    _edit_lines_for(tmp_path)
    edited = _member(text=AFTER, age=MARK)
    _view(edited)
    with caplog.at_level(logging.DEBUG):
        _runs(wired)
    assert _values() == {MAIN: "本文", FRIEND: "本文", OWN: f"本文（{WHERE}）\n{render.LINE_NOTE}"}
    for _, payload in _sent():
        assert payload["embeds"][0]["url"] == _link(edited, 1)
        text = json.dumps(payload, ensure_ascii=False)
        assert SECRET not in text and "二行目" not in text and "五行目" not in text
    assert SECRET not in caplog.text and WHERE not in caplog.text
    assert "UgkxMEMBER1" not in caplog.text
    state = json.dumps(_state(tmp_path), ensure_ascii=False)
    assert SECRET not in state and "二行目" not in state


def test_the_note_on_blank_lines_comes_with_line_numbers_only(wired, tmp_path):
    _seeded(wired, tmp_path, _member(text="a\nb", image_url="https://yt3.ggpht.com/abc=s640"))
    _edit_lines_for(tmp_path)
    _view(_member(text="x\ny", image_url="https://yt3.ggpht.com/def=s640", age=MARK))
    _runs(wired)
    assert _values()[OWN] == "本文（全体を書き換え）・画像" and _values()[MAIN] == "本文・画像"


def test_the_note_comes_with_every_line_number_or_count():
    def field(where):
        return render.post_edit_payload(_member(), "https://www.youtube.com/post/x", ["本文"], None,
                                        where)["embeds"][0]["fields"][0]["value"]
    for where in ("3 行中、先頭の 2 行を削除", "3 行中 2 行目のあとの 1 行を削除", "5 行中 3 行目を追加"):
        assert field(where) == f"本文（{where}）\n{render.LINE_NOTE}"
    for where in ("全体を書き換え", "すべての行を削除", "空行・空白だけ"):
        assert field(where) == f"本文（{where}）"


def test_posts_remembered_before_get_their_lines_on_the_next_run(wired, tmp_path):
    _seeded(wired, tmp_path, _member(text=BEFORE))
    _edit_lines_for(tmp_path)
    _forget_lines(tmp_path)
    notifier.run(wired, role="primary")  # unchanged: the announced text's lines are kept now
    assert "l" in _state(tmp_path)["post_edits"]["UgkxMEMBER1"]
    _view(_member(text=AFTER, age=MARK))
    _runs(wired)
    assert _values()[OWN].startswith(f"本文（{WHERE}）")


def test_an_edit_before_the_lines_were_kept_says_本文_only(wired, tmp_path):
    _seeded(wired, tmp_path, _member(text=BEFORE))
    _edit_lines_for(tmp_path)
    _forget_lines(tmp_path)
    _view(_member(text=AFTER, age=MARK))
    _runs(wired)
    assert set(_values().values()) == {"本文"}


def test_settling_an_edit_found_without_lines_drops_the_old_ones():
    state, now = State(), datetime.now(timezone.utc)
    post_edits.watch(state, [_member(text=BEFORE)], now, KEY)
    for _ in range(2):
        post_edits.watch(state, [_member(text=AFTER, age=MARK)], now, KEY)
    entry = state.post_edits["UgkxMEMBER1"]
    del entry["next"]["l"]  # e.g. found by a runner that does not keep lines
    post_edits.settle(state, post_edits.notice_id("UgkxMEMBER1", 1, entry["next"]), now.isoformat())
    assert entry["n"] == 1 and "l" not in entry  # never the lines of the text before
    post_edits.watch(state, [_member(text=AFTER, age=MARK)], now, KEY)
    assert entry["l"] == _hashes(AFTER)["l"]


def test_a_resend_to_the_own_server_keeps_the_line_numbers(wired, tmp_path, failing):
    _seeded(wired, tmp_path, _member(text=BEFORE))
    _edit_lines_for(tmp_path)
    failing.status, failing.channels = 503, {OWN}
    _view(_member(text=AFTER, age=MARK))
    _runs(wired)
    assert sorted(_values()) == sorted([MAIN, FRIEND])
    failing.status = None
    _runs(wired)
    assert [p["embeds"][0]["fields"][0]["value"] for p in _sent_to(OWN)] == [f"本文（{WHERE}）\n{render.LINE_NOTE}"]
    assert _values()[FRIEND] == "本文"


def _share(tmp_path, name, channel, kinds):
    store = FileStateStore(tmp_path / "state.json")
    state = store.load()
    state.destinations[name] = {"channels": {"default": channel}, "kinds": kinds}
    store.save(state)


def test_a_shared_channel_gets_the_line_numbers_only_if_every_destination_there_lists_them(wired, tmp_path):
    _seeded(wired, tmp_path, _member(text=BEFORE))
    _edit_lines_for(tmp_path)
    _share(tmp_path, "same", FRIEND, [*dests.DEFAULT_KINDS, "edit_lines"])  # with "friend", which does not
    _share(tmp_path, "mine", OWN, [*dests.DEFAULT_KINDS, "edit_lines"])  # with "own", which does
    _share(tmp_path, "chat", OWN, ["chat"])  # takes no edit notices: does not count
    _view(_member(text=AFTER, age=MARK))
    _runs(wired)
    assert [c for c, _ in _sent()].count(FRIEND) == 1  # one message per channel
    assert _values() == {MAIN: "本文", FRIEND: "本文", OWN: f"本文（{WHERE}）\n{render.LINE_NOTE}"}


def test_a_resend_decides_by_the_settings_then(wired, tmp_path, failing):
    _seeded(wired, tmp_path, _member(text=BEFORE))
    _edit_lines_for(tmp_path)
    failing.status, failing.channels = 503, {OWN}
    _view(_member(text=AFTER, age=MARK))
    _runs(wired)
    store = FileStateStore(tmp_path / "state.json")
    state = store.load()
    state.destinations["own"]["kinds"] = list(dests.DEFAULT_KINDS)  # the trial is turned off
    store.save(state)
    failing.status = None
    _runs(wired)
    assert [p["embeds"][0]["fields"][0]["value"] for p in _sent_to(OWN)] == ["本文"]


def test_edit_lines_is_never_main_s_nor_a_default_and_needs_the_edit_notices():
    main = dests.Destination(name="main", channels={"default": "1"})
    assert "edit_lines" not in main.kinds and "edit_lines" not in dests.DEFAULT_KINDS
    assert not main.shows("edit_lines", "member_post_edit")
    assert "edit_lines" not in dests.Destination.from_dict("x", {"channels": {"default": "2"}}).kinds
    own = dests.Destination.from_dict("own", {"channels": {"default": "3"},
                                              "kinds": [*dests.DEFAULT_KINDS, "edit_lines"]})
    assert own.shows("edit_lines", "member_post_edit") and not own.shows("edit_lines", "member_post")
    for left_out in ("member_post_edit", "member_post"):
        kinds = [k for k in [*dests.DEFAULT_KINDS, "edit_lines"] if k != left_out]
        assert not dests.Destination.from_dict("y", {"channels": {"default": "4"}, "kinds": kinds}
                                               ).shows("edit_lines", "member_post_edit")
    off = dests.Destination.from_dict("z", {"channels": {"default": "5"}, "enabled": False,
                                            "kinds": [*dests.DEFAULT_KINDS, "edit_lines"]})
    assert not off.shows("edit_lines", "member_post_edit")
    assert "edit_lines" not in dests.MENTION_KINDS


def test_cli_keeps_edit_lines_and_says_when_it_changes_nothing(cli_env, tmp_path, capsys):  # noqa: F811
    kinds = ",".join([*dests.DEFAULT_KINDS, "edit_lines"])
    assert dest_cli.cmd_add(cli_env, Args(name="own", channel="123456789012345678", kinds=kinds)) == 0
    out = capsys.readouterr().out
    assert "edit_lines" in out and "何も変わりません" not in out
    stored = json.loads((tmp_path / "state.json").read_text())["destinations"]["own"]
    assert "edit_lines" in stored["kinds"] and "edit_lines" not in stored["mentions"]
    assert dest_cli.cmd_add(cli_env, Args(name="own", channel="123456789012345678",
                                          kinds="video,member_post,edit_lines")) == 0
    assert "edit_lines は member_post_edit の通知に付ける" in capsys.readouterr().out
    assert dest_cli.cmd_add(cli_env, Args(name="own", channel="123456789012345678",
                                          kinds="video,member_post_edit,edit_lines")) == 0
    assert "何も変わりません" in capsys.readouterr().out  # no member_post: no edit notices either


def test_the_command_line_takes_edit_lines_without_a_mention_option(cli_env, tmp_path, monkeypatch):  # noqa: F811
    from achichi_notifier import __main__ as cli
    from achichi_notifier.config import Config
    for name in ("THUMB_DIR", "POST_ARCHIVE_FILE"):  # set by main(): restored (to unset) after the test
        monkeypatch.setenv(name, "unset by the test")
        monkeypatch.delenv(name)
    monkeypatch.setattr(Config, "from_env", classmethod(lambda c: cli_env))
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    kinds = ",".join([*dests.DEFAULT_KINDS, "edit_lines"])
    assert cli.main(["--env-file", str(env), "dest", "add", "own", "--channel", "123456789012345678",
                     "--kinds", kinds]) == 0
    assert "edit_lines" in json.loads((tmp_path / "state.json").read_text())["destinations"]["own"]["kinds"]

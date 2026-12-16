"""YouTubeClient.fetch_view_counts: the YouTube Data API (videos.list) for view counts."""

import pytest
import requests

from achichi_notifier import youtube
from achichi_notifier.config import Config
from achichi_notifier.youtube import YouTubeClient, YouTubeError

KEY = "AIza" + "k" * 35


class _Resp:
    def __init__(self, status: int, body):
        self.status_code = status
        self._body = body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _client(api_key=KEY):
    return YouTubeClient("UC", api_key=api_key)


def test_reads_the_counts_in_batches_of_fifty(monkeypatch):
    calls = []

    def fake_get(url, params=None, timeout=None, headers=None):
        calls.append((url, dict(params), dict(headers)))
        ids = params["id"].split(",")
        return _Resp(200, {"items": [{"id": i, "statistics": {"viewCount": str(n)}} for n, i in enumerate(ids)]})

    monkeypatch.setattr(youtube.requests, "get", fake_get)
    ids = [f"{n:011d}" for n in range(51)]
    counts = _client().fetch_view_counts(ids)
    assert len(calls) == 2 and [len(p["id"].split(",")) for _, p, _ in calls] == [50, 1]
    assert all(url == "https://www.googleapis.com/youtube/v3/videos" and p["part"] == "statistics"
               and h == {"X-Goog-Api-Key": KEY} and KEY not in str(p) for url, p, h in calls)
    assert counts[ids[0]] == 0 and counts[ids[49]] == 49 and counts[ids[50]] == 0


def test_leaves_out_videos_without_a_count(monkeypatch):
    body = {"items": [
        {"id": "aaaaaaaaaaa", "statistics": {"viewCount": "1915777"}},
        {"id": "bbbbbbbbbbb", "statistics": {}},  # count hidden
        {"id": "zzzzzzzzzzz", "statistics": {"viewCount": "5"}},  # never asked for
        "junk",
    ]}  # ccccccccccc (deleted / private) is not listed at all
    monkeypatch.setattr(youtube.requests, "get", lambda *a, **k: _Resp(200, body))
    assert _client().fetch_view_counts(["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"]) == {"aaaaaaaaaaa": 1915777}


@pytest.mark.parametrize("resp, expected", [
    (_Resp(403, {"error": {"code": 403, "errors": [{"reason": "quotaExceeded"}]}}), "HTTP 403 (quotaExceeded)"),
    (_Resp(400, {"error": {"errors": [{"reason": "badRequest"}, {"reason": "keyInvalid"}]}}),
     "HTTP 400 (badRequest, keyInvalid)"),
    (_Resp(500, ValueError("not json")), "HTTP 500"),
    (_Resp(200, ValueError("not json")), "no JSON object"),
    (_Resp(200, ["a list"]), "no JSON object"),
])
def test_errors_name_the_reason_but_never_the_key(monkeypatch, resp, expected):
    monkeypatch.setattr(youtube.requests, "get", lambda *a, **k: resp)
    with pytest.raises(YouTubeError) as caught:
        _client().fetch_view_counts(["aaaaaaaaaaa"])
    assert expected in str(caught.value) and KEY not in str(caught.value)


def test_a_network_error_never_quotes_the_url(monkeypatch):
    def fail(url, params=None, timeout=None, headers=None):
        raise requests.ConnectionError(f"Max retries exceeded with url: /youtube/v3/videos?key={KEY}")

    monkeypatch.setattr(youtube.requests, "get", fail)
    with pytest.raises(YouTubeError) as caught:
        _client().fetch_view_counts(["aaaaaaaaaaa"])
    assert str(caught.value) == "videos.list failed: ConnectionError"


def test_without_a_key_nothing_is_requested(monkeypatch):
    monkeypatch.setattr(youtube.requests, "get", lambda *a, **k: pytest.fail("no request without a key"))
    with pytest.raises(YouTubeError, match="YOUTUBE_API_KEY"):
        _client(api_key=None).fetch_view_counts(["aaaaaaaaaaa"])


def test_the_key_comes_from_the_env_and_is_never_shown(monkeypatch):
    for name in list(__import__("os").environ):
        if name.startswith(("YOUTUBE_", "DISCORD_", "STATE_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("YOUTUBE_API_KEY", f"  {KEY}  ")
    cfg = Config.from_env()
    assert cfg.youtube_api_key == KEY and KEY not in repr(cfg)
    assert YouTubeClient.from_config(cfg).api_key == KEY
    monkeypatch.setenv("YOUTUBE_API_KEY", " ")
    assert Config.from_env().youtube_api_key is None

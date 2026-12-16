"""Configuration loaded from environment variables (and an optional .env file)."""

from __future__ import annotations

import base64
import binascii
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_YOUTUBE_CHANNEL_ID = "UC8eitCE9Z6EwUCs-VUi1blg"  # @AchichiMela
DEFAULT_YOUTUBE_HANDLE = "@AchichiMela"

# Destination groups. Each can be routed to its own Discord channel / mention.
KINDS = ("video", "short", "live", "post")

# Stream slots whose title matches are never announced: a free chat room is a placeholder
# "upcoming stream" that never starts. Titles are NFKC-normalised before matching, so
# half-width katakana and full-width letters are covered; matching ignores case.
DEFAULT_EXCLUDE_LIVE_TITLES = r"フリーチャット|フリチャ|ふりーちゃっと|free[\s_-]*chat"
EXCLUDE_OFF = ("none", "off")


class ConfigError(Exception):
    pass


def load_dotenv(path: Path) -> None:
    """Minimal .env loader. Existing environment variables win."""
    if not path.is_file():
        return
    # utf-8-sig: files saved by Windows PowerShell 5.1 start with a BOM
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip()


def _env_number(name: str, default: float, cast=int):
    raw = _env(name)
    if raw is None:
        return default
    try:
        return cast(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number (got {raw!r})") from exc


def _decode_text(data: bytes) -> tuple[str | None, str | None]:
    try:
        return data.decode("utf-8-sig"), None
    except UnicodeDecodeError:
        return None, "cookie data is not UTF-8 text"


def decode_cookie_secret(value: str) -> tuple[str | None, str | None]:
    """YOUTUBE_COOKIES_B64 may hold base64 (std or url-safe, wrapped or not) or the raw
    cookies.txt text. Returns (text, error); errors never contain cookie values."""
    stripped = value.strip().lstrip("\ufeff")
    if stripped.startswith("#") or "\t" in stripped:
        return stripped, None
    compact = "".join(stripped.split())
    compact += "=" * (-len(compact) % 4)
    for altchars in (None, b"-_"):
        try:
            raw = base64.b64decode(compact, altchars=altchars, validate=True)
        except (binascii.Error, ValueError):
            continue
        return _decode_text(raw)
    return None, "YOUTUBE_COOKIES_B64 is neither base64 nor cookies.txt text"


@dataclass(frozen=True)
class CookieSource:
    origin: str | None  # "firefox" | "file" | "env" | None
    text: str | None
    error: str | None
    transient: bool = False  # may fix itself / by logging in again (Firefox profile)
    info: str | None = None  # counts only, never cookie names or values


def _env_path(name: str) -> Path | None:
    raw = _env(name)
    return Path(os.path.expandvars(raw)).expanduser() if raw else None


@dataclass(frozen=True)
class Config:
    discord_token: str | None
    channel_ids: dict[str, str]
    state_backend: str
    state_channel_id: str | None
    state_file: Path
    youtube_channel_id: str
    youtube_handle: str
    cookies_file: Path | None
    cookies_secret: str | None
    mentions: dict[str, str]
    fallback_after_minutes: int
    max_age_hours: float
    max_new_per_run: int
    member_check_minutes: int
    firefox_profile: Path | None = None
    firefox_exe: Path | None = None
    refresh_seconds: int = 150
    exclude_live_titles: str | None = DEFAULT_EXCLUDE_LIVE_TITLES  # regex; None = announce all
    # Where this runner keeps the current thumbnail of each video (the "before" image of a
    # thumbnail change notice). None: notices show the new thumbnail only.
    thumb_dir: Path | None = None
    # Where this runner keeps its local copy of the members-only posts (post_archive.py), for
    # `post-edits`. None: no copy is kept.
    post_archive_file: Path | None = None
    # YouTube Data API key (YOUTUBE_API_KEY): read view counts with videos.list (milestones.py).
    # None: they are read from the watch pages instead. Never shown (repr=False).
    youtube_api_key: str | None = field(default=None, repr=False)

    @classmethod
    def from_env(cls) -> Config:
        default_channel = _env("DISCORD_CHANNEL_ID")
        channel_ids: dict[str, str] = {}
        for kind in KINDS:
            channel = _env(f"DISCORD_CHANNEL_ID_{kind.upper()}", default_channel)
            if channel:
                channel_ids[kind] = channel

        mentions: dict[str, str] = {}
        for key in (*KINDS, "member_post"):
            value = _env(f"MENTION_{key.upper()}")
            if value:
                mentions[key] = value

        state_channel = _env("DISCORD_STATE_CHANNEL_ID")
        backend = (_env("STATE_BACKEND") or ("discord" if state_channel else "file")).lower()
        if backend not in ("discord", "file"):
            raise ConfigError("STATE_BACKEND must be 'discord' or 'file'")

        cookies_file = _env("YOUTUBE_COOKIES_FILE")

        exclude = _env("EXCLUDE_LIVE_TITLES", DEFAULT_EXCLUDE_LIVE_TITLES)
        if exclude.lower() in EXCLUDE_OFF:
            exclude = None
        else:
            try:
                compiled = re.compile(exclude)
            except re.error as exc:
                raise ConfigError(f"EXCLUDE_LIVE_TITLES is not a valid regular expression ({exc})") from exc
            if compiled.search(""):  # e.g. a stray "|" at the end: every stream would be dropped
                raise ConfigError("EXCLUDE_LIVE_TITLES matches an empty title, so it would hide every stream")

        return cls(
            discord_token=_env("DISCORD_BOT_TOKEN"),
            channel_ids=channel_ids,
            state_backend=backend,
            state_channel_id=state_channel,
            state_file=Path(_env("STATE_FILE", "state.json")).expanduser(),
            youtube_channel_id=_env("YOUTUBE_CHANNEL_ID", DEFAULT_YOUTUBE_CHANNEL_ID),
            youtube_handle=_env("YOUTUBE_HANDLE", DEFAULT_YOUTUBE_HANDLE),
            cookies_file=Path(cookies_file).expanduser() if cookies_file else None,
            cookies_secret=None if cookies_file else _env("YOUTUBE_COOKIES_B64"),
            mentions=mentions,
            fallback_after_minutes=_env_number("FALLBACK_AFTER_MINUTES", 15),
            max_age_hours=_env_number("MAX_AGE_HOURS", 72.0, float),
            max_new_per_run=_env_number("MAX_NEW_PER_RUN", 10),
            member_check_minutes=_env_number("MEMBER_CHECK_MINUTES", 10),
            firefox_profile=_env_path("YOUTUBE_FIREFOX_PROFILE"),
            firefox_exe=_env_path("FIREFOX_EXE"),
            refresh_seconds=_env_number("FIREFOX_REFRESH_SECONDS", 150),
            exclude_live_titles=exclude,
            thumb_dir=_env_path("THUMB_DIR"),
            post_archive_file=_env_path("POST_ARCHIVE_FILE"),
            youtube_api_key=_env("YOUTUBE_API_KEY"),
        )

    @property
    def cookies_configured(self) -> bool:
        return bool(self.firefox_profile or self.cookies_file or self.cookies_secret)

    def load_cookies(self) -> CookieSource:
        """Cookies for the member session. The bot's Firefox profile wins over files; when it
        cannot be read there is deliberately no fallback (a silent fallback would hide the
        problem and keep two logged-in sessions around)."""
        if self.firefox_profile:
            from .firefox_cookies import FirefoxCookieError, read_youtube_cookies
            try:
                result = read_youtube_cookies(self.firefox_profile)
            except FirefoxCookieError as exc:
                return CookieSource("firefox", None, f"Firefox profile: {exc}", exc.transient)
            except (OSError, ValueError) as exc:  # unexpected; never include the message text
                return CookieSource("firefox", None, f"Firefox profile: {exc.__class__.__name__}", True)
            return CookieSource("firefox", result.netscape_text, None, False, result.summary())
        text, error = self.read_cookie_text()
        origin = "file" if self.cookies_file else "env" if self.cookies_secret else None
        return CookieSource(origin, text, error)

    def read_cookie_text(self) -> tuple[str | None, str | None]:
        """Return (cookies.txt text, error) from YOUTUBE_COOKIES_FILE / _B64. A broken cookie
        setup must never stop the rest of the bot, so problems are reported, not raised."""
        if self.cookies_file:
            try:
                data = self.cookies_file.read_bytes()
            except OSError as exc:
                return None, f"cookie file unreadable ({exc.__class__.__name__})"
            return _decode_text(data)
        if self.cookies_secret:
            return decode_cookie_secret(self.cookies_secret)
        return None, None

    def require_discord(self) -> None:
        if not self.discord_token:
            raise ConfigError("DISCORD_BOT_TOKEN is not set")
        missing = [k for k in KINDS if k not in self.channel_ids]
        if missing:
            raise ConfigError(
                "DISCORD_CHANNEL_ID is not set (missing channel for: " + ", ".join(missing) + ")"
            )
        if self.state_backend == "discord" and not self.state_channel_id:
            raise ConfigError("STATE_BACKEND=discord requires DISCORD_STATE_CHANNEL_ID")

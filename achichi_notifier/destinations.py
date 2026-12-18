"""Where notifications go.

The channels in .env form the built-in "main" destination. More destinations (e.g. another,
larger Discord server) are added from the terminal with `achichi_notifier dest add ...` and
are stored in the shared state, so every runner (Windows primary, Mac fallback) picks them up
without editing any file.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import render

MAIN = "main"
# What a destination can receive. member_post is separate from post so a server can get
# public posts without the members-only links (or the other way round). thumbnail / title = a
# changed thumbnail / title of this channel's videos, shorts or streams; chat = this channel's
# messages in a live chat registered with `chat` (see chat.py); member_post_edit = an edit of a
# members-only post (see post_edits.py). Every destination takes them by default, like the other
# kinds. The opt-in kind goes to the .env destination ("main") only, unless a `dest add`
# destination lists it in --kinds: collab = start notices of `watch` streams on other channels.
# The extras are no notifications of their own but more detail in another kind's notices, only
# for a `dest add` destination whose --kinds lists them (never main, never by default, while
# they are tried out on the owner's own server): edit_lines = in member_post_edit notices, which
# lines of the text changed, by their numbers only (post_edits.text_where). The trial kinds
# are notifications of their own that go, the same way, only to a `dest add` destination whose
# --kinds list them: schedule = the free chat slot's thumbnail (the weekly schedule) changed;
# forecast = once a day, when the videos registered with `milestone` should reach their view
# counts; reminder = a stream slot begins in about five minutes. milestone (a registered video
# passed its view count) and reschedule (a stream slot's start time was moved) are ordinary kinds.
KIND_CHOICES = ("video", "short", "live", "post", "member_post", "collab", "thumbnail", "title", "chat",
                "member_post_edit", "edit_lines", "schedule", "milestone", "forecast", "reschedule", "reminder")
OPT_IN_KINDS = ("collab",)
EXTRA_KINDS = {"edit_lines": "member_post_edit"}  # extra -> the kind whose notices carry it
TRIAL_KINDS = ("schedule", "forecast", "reminder")
DEFAULT_KINDS = tuple(k for k in KIND_CHOICES
                      if k not in OPT_IN_KINDS and k not in EXTRA_KINDS and k not in TRIAL_KINDS)
MAIN_KINDS = tuple(k for k in KIND_CHOICES if k not in EXTRA_KINDS and k not in TRIAL_KINDS)
MENTION_KINDS = tuple(k for k in KIND_CHOICES if k not in EXTRA_KINDS)  # an extra sends nothing of its own
# Kinds that link to a members-only post besides member_post itself: a destination leaving
# member_post out (no members-only links on that server) gets none of them either.
NEEDS_MEMBER_POST = ("member_post_edit",)
CHANNEL_GROUPS = ("video", "short", "live", "post")
# Destination kind -> the kind whose mention it uses when it has none of its own.
MENTION_FALLBACK = {"member_post": "post", "collab": "live"}


def kind_key(kind: str) -> str:
    """Notification kind (render.HEADLINES key) -> destination kind key."""
    return render.DEST_KINDS.get(kind) or render.GROUPS[kind]


@dataclass
class Destination:
    name: str
    channels: dict[str, str]  # "default" and/or video/short/live/post -> channel id
    mentions: dict[str, str] = field(default_factory=dict)  # kind key -> mention text
    kinds: set[str] = field(default_factory=lambda: set(MAIN_KINDS))  # main: every kind, no extra
    enabled: bool = True

    def wants(self, kind: str) -> bool:
        key = kind_key(kind)
        if key in NEEDS_MEMBER_POST and "member_post" not in self.kinds:
            return False
        return self.enabled and key in self.kinds

    def shows(self, extra: str, kind: str) -> bool:
        """Whether this destination's notices of `kind` carry the extra detail `extra`."""
        return EXTRA_KINDS.get(extra) == kind_key(kind) and extra in self.kinds and self.wants(kind)

    def channel_for(self, kind: str) -> str | None:
        group = render.GROUPS[kind]
        return self.channels.get(group) or self.channels.get("default")

    def mention_for(self, kind: str) -> str | None:
        key = kind_key(kind)
        return self.mentions.get(key) or self.mentions.get(MENTION_FALLBACK.get(key, ""))

    def all_channels(self) -> list[str]:
        return sorted(set(self.channels.values()))

    def to_dict(self) -> dict:
        return {
            "channels": dict(self.channels),
            "mentions": dict(self.mentions),
            "kinds": sorted(self.kinds),
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, name: str, data: dict) -> Destination:
        kinds = data.get("kinds")
        return cls(
            name=name,
            channels={k: str(v) for k, v in (data.get("channels") or {}).items() if v},
            mentions={k: str(v) for k, v in (data.get("mentions") or {}).items() if v},
            kinds=set(kinds) & set(KIND_CHOICES) if kinds is not None else set(DEFAULT_KINDS),
            enabled=bool(data.get("enabled", True)),
        )


def main_destination(cfg) -> Destination | None:
    """The destination defined by .env (DISCORD_CHANNEL_ID / _VIDEO ... and MENTION_*)."""
    if not cfg.channel_ids:
        return None
    mentions = dict(cfg.mentions)
    return Destination(name=MAIN, channels=dict(cfg.channel_ids), mentions=mentions)


def resolve(cfg, state) -> list[Destination]:
    """All destinations: main (from .env) first, then the ones stored in the shared state."""
    result = [d for d in (main_destination(cfg),) if d is not None]
    for name, data in sorted((state.destinations or {}).items()):
        if name == MAIN:
            continue
        dest = Destination.from_dict(name, data)
        if dest.channels:
            result.append(dest)
    return result

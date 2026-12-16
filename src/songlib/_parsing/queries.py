"""Read-only lookup, selector matching, and mixer/plugin query helpers (L2R)."""

from __future__ import annotations

from collections import Counter
from typing import Any

from .._core.models import (
    SongChannel,
    SongInsert,
    SongNotFoundError,
    SongSessionLike,
    SongTrack,
    SongValidationError,
)


def find_track(session: SongSessionLike, name_or_index: str | int) -> SongTrack:
    """Resolve a track by exact/case-insensitive name or 0-based index."""
    if isinstance(name_or_index, int) and not isinstance(name_or_index, bool):
        if 0 <= name_or_index < len(session.tracks):
            return session.tracks[name_or_index]
        raise SongNotFoundError(f"Track index out of range: {name_or_index}")
    needle = str(name_or_index)
    for trk in session.tracks:
        if trk.name == needle:
            return trk
    low = needle.lower()
    for trk in session.tracks:
        if trk.name.lower() == low:
            return trk
    raise SongNotFoundError(f"Track not found: {name_or_index!r}")


def find_channel(session: SongSessionLike, name_or_index: str | int) -> SongChannel:
    """Resolve a mixer channel by 0-based index, exact/case-insensitive name/label, or UID."""
    if isinstance(name_or_index, int) and not isinstance(name_or_index, bool):
        if 0 <= name_or_index < len(session.channels):
            return session.channels[name_or_index]
        raise SongNotFoundError(f"Channel index out of range: {name_or_index}")
    needle = str(name_or_index)
    for ch in session.channels:
        if ch.name == needle or ch.label == needle or (ch.uid and ch.uid == needle):
            return ch
    low = needle.lower()
    for ch in session.channels:
        if ch.name.lower() == low or ch.label.lower() == low:
            return ch
    raise SongNotFoundError(f"Channel not found: {name_or_index!r}")


_VALID_SELECTOR_KEYS: frozenset[str] = frozenset({"index", "kind", "name", "label", "uid"})


def match_channel_selector(channels: tuple[SongChannel, ...], selector: dict[str, Any]) -> list[SongChannel]:
    """Return channels matching a declarative selector dict (``name``, ``label``, ``uid``, ``kind``, ``index``)."""
    if not selector:
        raise SongValidationError("Channel selector cannot be empty")
    unknown = set(selector) - _VALID_SELECTOR_KEYS
    if unknown:
        raise SongValidationError(f"Unknown channel selector key(s): {sorted(unknown)}")
    matches: list[SongChannel] = []
    for ch in channels:
        if "index" in selector and ch.index != selector["index"]:
            continue
        if "uid" in selector and ch.uid != selector["uid"]:
            continue
        if "kind" in selector and ch.kind.lower() != str(selector["kind"]).lower():
            continue
        if "name" in selector and ch.name.lower() != str(selector["name"]).lower():
            continue
        if "label" in selector and ch.label.lower() != str(selector["label"]).lower():
            continue
        matches.append(ch)
    return matches


def resolve_track_channel(session: SongSessionLike, track: SongTrack) -> SongChannel | None:
    """Find the mixer :class:`SongChannel` paired with *track* via ``channel_id`` or name."""
    if track.channel_id:
        for ch in session.channels:
            if ch.uid == track.channel_id:
                return ch
    low = track.name.lower()
    for ch in session.channels:
        if ch.label.lower() == low or ch.name.lower() == low:
            return ch
    return None


def list_all_inserts(session: SongSessionLike) -> tuple[tuple[SongChannel, SongInsert], ...]:
    """Return all ``(channel, insert)`` pairs across the mixer."""
    pairs: list[tuple[SongChannel, SongInsert]] = []
    for ch in session.channels:
        for ins in ch.inserts:
            pairs.append((ch, ins))
    return tuple(pairs)


def summarize_plugins(session: SongSessionLike) -> dict[str, Any]:
    """Aggregate plugin usage counts by name and format (Stock/VST3/VST2/AU)."""
    by_name: Counter[str] = Counter()
    by_format: Counter[str] = Counter()
    bypassed = 0
    total = 0
    for _ch, ins in list_all_inserts(session):
        total += 1
        by_name[ins.name] += 1
        by_format[ins.plugin_format or "Unknown"] += 1
        if ins.bypassed:
            bypassed += 1
    return {
        "total_instances": total,
        "unique_plugins": len(by_name),
        "bypassed_instances": bypassed,
        "by_format": dict(sorted(by_format.items())),
        "by_name": dict(by_name.most_common()),
    }

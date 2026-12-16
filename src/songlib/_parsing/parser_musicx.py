"""Parser for ``Performances/**/*.musicx`` UBJSON MIDI performances (L2R)."""

from __future__ import annotations

from typing import Any

from .._core.archive import SongArchive
from .._core.models import (
    SongControllerEnvelope,
    SongCorruptFileError,
    SongEnvelopePoint,
    SongMidiNote,
    SongMusicPerformance,
)
from .._core.ubjson import parse_ubjson


def _parse_envelope_points(raw_events: Any) -> tuple[SongEnvelopePoint, ...]:
    if not isinstance(raw_events, list):
        return ()
    points: list[SongEnvelopePoint] = []
    for item in raw_events:
        if not isinstance(item, dict) or "value" not in item:
            continue
        start_val = item.get("start")
        points.append(
            SongEnvelopePoint(
                value=float(item["value"]),
                start=float(start_val) if start_val is not None else None,
            )
        )
    return tuple(points)


def parse_musicx_bytes(entry_name: str, raw: bytes) -> SongMusicPerformance:
    """Decode one ``.musicx`` UBJSON payload into a :class:`SongMusicPerformance`."""
    doc = parse_ubjson(raw)
    if not isinstance(doc, dict):
        raise SongCorruptFileError(f"Expected UBJSON object in {entry_name}, got {type(doc).__name__}")

    raw_tf = doc.get("timeFormat")
    time_format = int(raw_tf) if isinstance(raw_tf, int) else None

    notes: list[SongMidiNote] = []
    other: list[Any] = []
    for idx, ev in enumerate(doc.get("events") or ()):
        if isinstance(ev, dict) and "pitch" in ev and "start" in ev:
            notes.append(
                SongMidiNote(
                    start=float(ev.get("start", 0.0)),
                    pitch=int(ev.get("pitch", 60)),
                    note_id=int(ev.get("noteId", idx + 1)),
                    length=float(ev.get("length", 0.25)),
                    velocity=float(ev.get("velocity", 0.8)),
                )
            )
        else:
            other.append(ev)

    envelopes: list[SongControllerEnvelope] = []
    for env in doc.get("envelopes") or ():
        if not isinstance(env, dict):
            continue
        identity = str(env.get("identity", ""))
        title = str(env.get("title", ""))
        envelopes.append(
            SongControllerEnvelope(
                identity=identity,
                title=title,
                points=_parse_envelope_points(env.get("events")),
            )
        )

    return SongMusicPerformance(
        entry_name=entry_name,
        time_format=time_format,
        notes=tuple(notes),
        controller_envelopes=tuple(envelopes),
        other_events=tuple(other),
    )


def parse_all_performances(
    archive: SongArchive,
    warnings: list[str],
) -> dict[str, SongMusicPerformance]:
    """Parse all ``Performances/**/*.musicx`` entries in *archive*."""
    result: dict[str, SongMusicPerformance] = {}
    for entry_name in archive.entries_under("Performances/", suffix=".musicx"):
        try:
            result[entry_name] = parse_musicx_bytes(entry_name, archive.read_bytes(entry_name))
        except (SongCorruptFileError, ValueError, TypeError) as exc:
            warnings.append(f"Failed to parse {entry_name}: {exc}")
    return result

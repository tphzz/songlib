"""Surgical UBJSON patching for ``Performances/**/*.musicx`` MIDI performances (L3)."""

from __future__ import annotations

from collections.abc import Sequence
import math
from typing import Any

from .._core.models import (
    SongCorruptFileError,
    SongEnvelopePoint,
    SongMidiNote,
    SongValidationError,
)
from .._core.ubjson import dump_ubjson, parse_ubjson
from .document import SongBuffer


def _load_musicx_doc(buf: SongBuffer, entry_name: str) -> dict[str, Any]:
    doc = parse_ubjson(buf.read_bytes(entry_name))
    if not isinstance(doc, dict):
        raise SongCorruptFileError(f"Expected UBJSON object in {entry_name}")
    return doc


def _next_note_id(events: list[Any]) -> int:
    max_id = 0
    for ev in events:
        if isinstance(ev, dict) and isinstance(ev.get("noteId"), int):
            max_id = max(max_id, ev["noteId"])
    return max_id + 1


def add_midi_notes(buf: SongBuffer, entry_name: str, notes: Sequence[SongMidiNote]) -> int:
    """Append *notes* to a ``.musicx`` UBJSON entry and sort note events by ``start``."""
    doc = _load_musicx_doc(buf, entry_name)
    events = list(doc.get("events") or [])
    next_id = _next_note_id(events)
    for note in notes:
        if not (0 <= note.pitch <= 127):
            raise SongValidationError(f"MIDI pitch must be 0..127, got {note.pitch}")
        if not math.isfinite(note.start) or not math.isfinite(note.length) or note.length < 0.0:
            raise SongValidationError(f"Invalid note timing start={note.start!r}, length={note.length!r}")
        if not math.isfinite(note.velocity) or not (0.0 <= note.velocity <= 1.0):
            raise SongValidationError(f"MIDI velocity must be finite and 0.0..1.0, got {note.velocity}")
        nid = note.note_id if note.note_id > 0 else next_id
        next_id = max(next_id, nid + 1)
        events.append(
            {
                "start": float(note.start),
                "pitch": int(note.pitch),
                "noteId": int(nid),
                "length": float(note.length),
                "velocity": float(note.velocity),
            }
        )
    events.sort(key=lambda e: (float(e.get("start", 0.0)) if isinstance(e, dict) else 0.0))
    doc["events"] = events
    buf.write_bytes(entry_name, dump_ubjson(doc))
    return len(notes)


def transpose_midi_notes(buf: SongBuffer, entry_name: str, semitones: int) -> int:
    """Transpose all MIDI notes in *entry_name* by *semitones*, clamping to 0..127."""
    doc = _load_musicx_doc(buf, entry_name)
    events = list(doc.get("events") or [])
    count = 0
    for ev in events:
        if isinstance(ev, dict) and "pitch" in ev:
            ev["pitch"] = max(0, min(127, int(ev["pitch"]) + int(semitones)))
            count += 1
    doc["events"] = events
    buf.write_bytes(entry_name, dump_ubjson(doc))
    return count


def quantize_midi_notes(
    buf: SongBuffer,
    entry_name: str,
    *,
    grid_beats: float = 0.25,
    strength: float = 1.0,
) -> int:
    """Quantize MIDI note start times in *entry_name* toward *grid_beats*."""
    if not math.isfinite(grid_beats) or grid_beats <= 0.0:
        raise SongValidationError(f"grid_beats must be finite and > 0, got {grid_beats}")
    if not math.isfinite(strength) or not (0.0 <= strength <= 1.0):
        raise SongValidationError(f"strength must be finite and in [0.0, 1.0], got {strength}")
    doc = _load_musicx_doc(buf, entry_name)
    events = list(doc.get("events") or [])
    count = 0
    for ev in events:
        if isinstance(ev, dict) and "pitch" in ev and "start" in ev:
            raw = float(ev["start"])
            snapped = round(raw / grid_beats) * grid_beats
            ev["start"] = round(raw + (snapped - raw) * strength, 6)
            count += 1
    doc["events"] = events
    buf.write_bytes(entry_name, dump_ubjson(doc))
    return count


def scale_midi_velocity(buf: SongBuffer, entry_name: str, factor: float) -> int:
    """Scale MIDI note velocities in *entry_name* by *factor*, clamping to [0.0, 1.0]."""
    if not math.isfinite(factor) or factor < 0.0:
        raise SongValidationError(f"Velocity scale factor must be finite and >= 0, got {factor}")
    doc = _load_musicx_doc(buf, entry_name)
    events = list(doc.get("events") or [])
    count = 0
    for ev in events:
        if isinstance(ev, dict) and "pitch" in ev and "velocity" in ev:
            ev["velocity"] = round(max(0.0, min(1.0, float(ev["velocity"]) * factor)), 6)
            count += 1
    doc["events"] = events
    buf.write_bytes(entry_name, dump_ubjson(doc))
    return count


def set_musicx_cc_envelope(
    buf: SongBuffer,
    entry_name: str,
    *,
    cc_number: int,
    points: Sequence[SongEnvelopePoint],
    title: str | None = None,
) -> None:
    """Create or replace a ``Control/<cc_number>`` envelope inside *entry_name*."""
    if not (0 <= cc_number <= 127):
        raise SongValidationError(f"MIDI CC number must be 0..127, got {cc_number}")
    doc = _load_musicx_doc(buf, entry_name)
    identity = f"Control/{cc_number}"
    envelopes = [
        env for env in (doc.get("envelopes") or [])
        if not (isinstance(env, dict) and env.get("identity") == identity)
    ]
    encoded_pts = [
        ({"start": float(pt.start), "value": float(pt.value)} if pt.start is not None else {"value": float(pt.value)})
        for pt in points
    ]
    envelopes.append({"identity": identity, "title": title or f"CC {cc_number}", "events": encoded_pts})
    doc["envelopes"] = envelopes
    buf.write_bytes(entry_name, dump_ubjson(doc))

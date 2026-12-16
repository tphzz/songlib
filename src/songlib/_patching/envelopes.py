"""Surgical UBJSON patching for ``Envelopes/**/*.envelopex`` automation lanes (L3)."""

from __future__ import annotations

from collections.abc import Sequence

from .._core.models import SongEnvelopePoint
from .._core.ubjson import dump_ubjson, parse_ubjson
from .._core.units import env_from_db
from .document import SongBuffer


def set_automation_points(
    buf: SongBuffer,
    entry_name: str,
    points: Sequence[SongEnvelopePoint],
    *,
    bipolar: bool | None = None,
) -> None:
    """Create or replace an ``.envelopex`` UBJSON automation lane with *points*."""
    doc: dict[str, object] = {}
    if buf.has_entry(entry_name):
        parsed = parse_ubjson(buf.read_bytes(entry_name))
        if isinstance(parsed, dict):
            doc = dict(parsed)
    if bipolar is not None:
        doc["bipolar"] = bool(bipolar)
    elif "bipolar" not in doc:
        doc["bipolar"] = False
    doc["events"] = [
        ({"start": float(pt.start), "value": float(pt.value)} if pt.start is not None else {"value": float(pt.value)})
        for pt in points
    ]
    buf.write_bytes(entry_name, dump_ubjson(doc))


def set_volume_automation_db(
    buf: SongBuffer,
    entry_name: str,
    breakpoints_db: Sequence[tuple[float | None, float]],
) -> None:
    """Write ``(beat_or_none, volume_db)`` breakpoints into a fader ``.envelopex`` lane."""
    pts = tuple(
        SongEnvelopePoint(value=env_from_db(db), start=beat)
        for beat, db in breakpoints_db
    )
    set_automation_points(buf, entry_name, pts, bipolar=False)

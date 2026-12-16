"""Parser for ``Envelopes/**/*.envelopex`` UBJSON automation lanes (L2R)."""

from __future__ import annotations

from pathlib import PurePosixPath

from .._core.archive import SongArchive
from .._core.models import (
    SongAutomationLane,
    SongCorruptFileError,
    SongEnvelopePoint,
)
from .._core.ubjson import parse_ubjson


def _split_envelope_identity(entry_name: str) -> tuple[str, str]:
    parts = PurePosixPath(entry_name).parts
    # Typical paths: Envelopes/<Channel>/<Param>.envelopex or Envelopes/<Sub>/<Channel>/<Param>.envelopex
    stem = PurePosixPath(entry_name).stem
    if len(parts) >= 3:
        channel = "/".join(parts[1:-1])
        return channel, stem
    return "", stem


def parse_envelopex_bytes(entry_name: str, raw: bytes) -> SongAutomationLane:
    """Decode one ``.envelopex`` UBJSON payload into a :class:`SongAutomationLane`."""
    doc = parse_ubjson(raw)
    if not isinstance(doc, dict):
        raise SongCorruptFileError(f"Expected UBJSON object in {entry_name}, got {type(doc).__name__}")
    channel_name, parameter = _split_envelope_identity(entry_name)
    bipolar = bool(doc.get("bipolar", False))
    points: list[SongEnvelopePoint] = []
    for item in doc.get("events") or ():
        if not isinstance(item, dict) or "value" not in item:
            continue
        start_val = item.get("start")
        points.append(
            SongEnvelopePoint(
                value=float(item["value"]),
                start=float(start_val) if start_val is not None else None,
            )
        )
    return SongAutomationLane(
        entry_name=entry_name,
        channel_name=channel_name,
        parameter=parameter,
        bipolar=bipolar,
        points=tuple(points),
    )


def parse_all_envelopes(
    archive: SongArchive,
    warnings: list[str],
) -> tuple[SongAutomationLane, ...]:
    """Parse all ``Envelopes/**/*.envelopex`` and ``ClipData/**/*.envelopex`` entries in *archive*."""
    lanes: list[SongAutomationLane] = []
    entries = list(archive.entries_under("Envelopes/", suffix=".envelopex")) + list(
        archive.entries_under("ClipData/", suffix=".envelopex")
    )
    for entry_name in entries:
        try:
            lanes.append(parse_envelopex_bytes(entry_name, archive.read_bytes(entry_name)))
        except (SongCorruptFileError, ValueError, TypeError) as exc:
            warnings.append(f"Failed to parse {entry_name}: {exc}")
    return tuple(lanes)

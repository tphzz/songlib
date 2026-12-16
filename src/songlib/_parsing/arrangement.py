"""High-level arrangement, note-density, and timeline overview helpers (L2R)."""

from __future__ import annotations

from dataclasses import dataclass

from .._core.models import SongSessionLike


@dataclass(frozen=True, slots=True)
class SongArrangementSummary:
    """Compact summary of a song's timeline length, tracks, notes, and sections."""

    title: str
    bpm: float
    sample_rate: int | None
    bit_depth: int | None
    duration_seconds: float
    track_count: int
    audio_track_count: int
    instrument_track_count: int
    folder_track_count: int
    channel_count: int
    total_events: int
    total_notes: int
    marker_count: int
    section_count: int


def summarize_arrangement(session: SongSessionLike) -> SongArrangementSummary:
    """Compute a high-level arrangement summary for *session*."""
    audio_tracks = sum(1 for t in session.tracks if (t.media_type or "").lower() == "audio")
    inst_tracks = sum(
        1 for t in session.tracks
        if (t.media_type or "").lower() in ("music", "instrument") or t.tag == "SynthTrack"
    )
    folder_tracks = sum(1 for t in session.tracks if t.tag == "FolderTrack")
    total_events = sum(len(t.events) for t in session.tracks)
    total_notes = sum(len(p.notes) for p in session.performances.values())

    max_end = session.info.length_seconds or 0.0
    for trk in session.tracks:
        for ev in trk.events:
            end_s = ev.start_seconds + ev.length_seconds
            if end_s > max_end:
                max_end = end_s

    return SongArrangementSummary(
        title=session.info.title,
        bpm=session.info.tempo_bpm,
        sample_rate=session.info.sample_rate,
        bit_depth=session.info.bit_depth,
        duration_seconds=round(max_end, 3),
        track_count=len(session.tracks),
        audio_track_count=audio_tracks,
        instrument_track_count=inst_tracks,
        folder_track_count=folder_tracks,
        channel_count=len(session.channels),
        total_events=total_events,
        total_notes=total_notes,
        marker_count=len(session.markers),
        section_count=len(session.sections),
    )

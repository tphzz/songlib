"""Diagnostics, session diffing, media-pool auditing, and placeholder audio generation (L4)."""

from __future__ import annotations

from collections.abc import Sequence
import math
from pathlib import Path
from typing import Any

from ._core.archive import SongArchive, verify_song_archive
from ._core.audio_media import write_placeholder_wav
from ._core.io import is_safe_basename, is_unsafe_local_path
from ._core.models import (
    SongArchiveCheckResult,
    SongEntryDiff,
    SongHealthFlag,
    SongHealthReport,
    SongMissingAudioReport,
    SongRelinkReport,
    SongSessionDiff,
    SongSessionLike,
    SongValidationError,
)
from ._parsing.parser import parse_song_archive
from ._parsing.relink import audit_media_pool


def _load_archive(source: str | Path | bytes | SongArchive) -> SongArchive:
    if isinstance(source, SongArchive):
        return source
    if isinstance(source, (bytes, bytearray, memoryview)):
        return SongArchive(bytes(source))
    return SongArchive.from_file(source)


def diff_song_entries(
    source_a: str | Path | bytes | SongArchive,
    source_b: str | Path | bytes | SongArchive,
) -> tuple[SongEntryDiff, ...]:
    """Compare ZIP entries between two ``.song`` archives by size and SHA-256."""
    ha = _load_archive(source_a).entry_hashes()
    hb = _load_archive(source_b).entry_hashes()
    diffs: list[SongEntryDiff] = []
    for name in sorted(set(ha) | set(hb)):
        in_a = name in ha
        in_b = name in hb
        if in_a and not in_b:
            diffs.append(SongEntryDiff(name, "removed", size_a=ha[name][0], sha256_a=ha[name][1]))
        elif in_b and not in_a:
            diffs.append(SongEntryDiff(name, "added", size_b=hb[name][0], sha256_b=hb[name][1]))
        elif ha[name][1] != hb[name][1]:
            diffs.append(
                SongEntryDiff(
                    name, "modified",
                    size_a=ha[name][0], size_b=hb[name][0],
                    sha256_a=ha[name][1], sha256_b=hb[name][1],
                )
            )
    return tuple(diffs)


def diff_songs(
    source_a: str | Path | bytes | SongArchive,
    source_b: str | Path | bytes | SongArchive,
) -> SongSessionDiff:
    """Compute a semantic and ZIP-entry diff between two ``.song`` files."""
    arch_a = _load_archive(source_a)
    arch_b = _load_archive(source_b)
    sa = parse_song_archive(arch_a)
    sb = parse_song_archive(arch_b)

    info_changes: dict[str, tuple[Any, Any]] = {}
    for attr in ("title", "artist", "generator", "sample_rate", "bit_depth", "tempo_bpm", "pan_law_db"):
        va, vb = getattr(sa.info, attr), getattr(sb.info, attr)
        if va != vb:
            info_changes[attr] = (va, vb)

    tracks_a = {t.name for t in sa.tracks}
    tracks_b = {t.name for t in sb.tracks}
    ch_a = {c.label or c.name: c for c in sa.channels}
    ch_b = {c.label or c.name: c for c in sb.channels}

    channel_changes: dict[str, dict[str, tuple[Any, Any]]] = {}
    insert_changes: list[str] = []
    for name in sorted(set(ch_a) & set(ch_b)):
        ca, cb = ch_a[name], ch_b[name]
        delta: dict[str, tuple[Any, Any]] = {}
        for attr in ("volume_db", "pan", "muted", "solo", "color", "output_name", "automation_mode"):
            va, vb = getattr(ca, attr), getattr(cb, attr)
            if va != vb:
                delta[attr] = (va, vb)
        if delta:
            channel_changes[name] = delta
        ins_a = [(i.slot_name, i.name, i.bypassed, i.state_hash) for i in ca.inserts]
        ins_b = [(i.slot_name, i.name, i.bypassed, i.state_hash) for i in cb.inserts]
        if ins_a != ins_b:
            insert_changes.append(f"{name}: {len(ins_a)} -> {len(ins_b)} inserts")

    return SongSessionDiff(
        info_changes=info_changes,
        tracks_added=tuple(sorted(tracks_b - tracks_a)),
        tracks_removed=tuple(sorted(tracks_a - tracks_b)),
        channels_added=tuple(sorted(set(ch_b) - set(ch_a))),
        channels_removed=tuple(sorted(set(ch_a) - set(ch_b))),
        channel_changes=channel_changes,
        insert_changes=tuple(insert_changes),
        entry_diffs=diff_song_entries(arch_a, arch_b),
    )


def relink_check(
    session: SongSessionLike,
    *,
    search_dirs: Sequence[str | Path] = (),
) -> SongRelinkReport:
    """Audit audio references in *session* for missing, external, or unused clips."""
    return audit_media_pool(session, search_dirs=search_dirs)


def health_report(session: SongSessionLike) -> SongHealthReport:
    """Run non-destructive hygiene checks on *session*."""
    flags: list[SongHealthFlag] = []
    for warn in session.warnings:
        flags.append(SongHealthFlag("warning", "parse_warning", warn))

    for ch in session.channels:
        if ch.muted:
            flags.append(SongHealthFlag("info", "muted_channel", f"Channel '{ch.label}' is muted"))
        if ch.solo:
            flags.append(SongHealthFlag("warning", "soloed_channel", f"Channel '{ch.label}' is soloed"))
        for ins in ch.inserts:
            if ins.preset_missing:
                flags.append(
                    SongHealthFlag(
                        "warning", "missing_preset",
                        f"Channel '{ch.label}' insert '{ins.name}' references missing preset {ins.preset_path}",
                    )
                )

    rel = audit_media_pool(session)
    if rel.missing_count:
        flags.append(
            SongHealthFlag("warning", "missing_media", f"{rel.missing_count} media clip(s) missing on disk")
        )
    if rel.external_count:
        flags.append(
            SongHealthFlag("info", "external_media", f"{rel.external_count} media clip(s) outside song folder")
        )

    total_notes = sum(len(p.notes) for p in session.performances.values())
    return SongHealthReport(
        song_title=session.info.title,
        track_count=len(session.tracks),
        channel_count=len(session.channels),
        total_notes=total_notes,
        media_count=len(session.media),
        flags=tuple(flags),
    )


def _safe_placeholder_filename(raw_name: str, media_id: str, used: set[str]) -> str:
    base = Path(raw_name).name if raw_name else ""
    if base and is_safe_basename(base):
        candidate = Path(base).with_suffix(".wav").name
    else:
        clean_id = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in media_id).strip("_") or "clip"
        candidate = f"{clean_id}.wav"
        if not is_safe_basename(candidate):
            candidate = f"clip_{candidate}"
    if candidate.lower() not in used:
        used.add(candidate.lower())
        return candidate
    stem = Path(candidate).stem
    clean_id = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in media_id).strip("_") or "dup"
    idx = 1
    while True:
        alt = f"{stem}_{clean_id}.wav" if idx == 1 else f"{stem}_{clean_id}_{idx}.wav"
        if alt.lower() not in used:
            used.add(alt.lower())
            return alt
        idx += 1


def generate_missing_audio_report(
    session: SongSessionLike,
    output_dir: str | Path,
    *,
    mode: str = "silence",
    frequency_hz: float = 1000.0,
    gain_db: float = -18.0,
    default_duration_seconds: float = 1.0,
    dry_run: bool = False,
    overwrite: bool = False,
) -> SongMissingAudioReport:
    """Synthesize placeholder WAV files into *output_dir* and return a structured summary report."""
    out_root = Path(output_dir)
    if is_unsafe_local_path(out_root):
        raise SongValidationError(f"Refusing unsafe output_dir: {out_root}")
    if mode not in ("silence", "sine"):
        raise SongValidationError(f"Unsupported placeholder mode: {mode!r}")
    if not math.isfinite(frequency_hz) or frequency_hz <= 0.0:
        raise SongValidationError(f"frequency_hz must be finite and > 0, got {frequency_hz!r}")
    if not math.isfinite(gain_db) or not (-200.0 <= gain_db <= 24.0):
        raise SongValidationError(f"gain_db must be finite in [-200.0, 24.0], got {gain_db!r}")
    if not math.isfinite(default_duration_seconds) or default_duration_seconds <= 0.0:
        raise SongValidationError("default_duration_seconds must be finite and > 0")
    report = audit_media_pool(session)
    clip_by_id = {c.media_id: c for c in session.media}
    created: list[Path] = []
    skipped_existing: list[str] = []
    used_names: set[str] = set()
    for issue in report.issues:
        if issue.status != "missing":
            continue
        clip = clip_by_id.get(issue.media_id)
        clip_sr = clip.sample_rate if (clip and clip.sample_rate and clip.sample_rate > 0) else None
        sess_sr = session.info.sample_rate if (session.info.sample_rate and session.info.sample_rate > 0) else None
        sr = clip_sr or sess_sr or 48000
        bd = (clip.bit_depth if clip and clip.bit_depth in (16, 24, 32) else 24)
        ch = (clip.channels if clip and clip.channels and clip.channels > 0 else 2)
        frames = (
            clip.frame_count
            if (clip and clip.frame_count and clip.frame_count > 0)
            else max(1, int(round(sr * default_duration_seconds)))
        )
        fname = _safe_placeholder_filename(issue.filename, issue.media_id, used_names)
        dest = out_root / fname
        if dest.exists() and not overwrite:
            skipped_existing.append(str(dest))
            continue
        if dry_run:
            created.append(dest)
            continue
        created.append(
            write_placeholder_wav(
                dest,
                sample_rate=sr,
                channels=ch,
                bit_depth=bd,
                frames=frames,
                mode=mode,
                frequency_hz=frequency_hz,
                gain_db=gain_db,
            )
        )
    return SongMissingAudioReport(
        output_dir=out_root,
        created_files=tuple(created),
        skipped_existing=tuple(skipped_existing),
        dry_run=dry_run,
    )


def generate_missing_audio(
    session: SongSessionLike,
    output_dir: str | Path,
    *,
    mode: str = "silence",
    frequency_hz: float = 1000.0,
    gain_db: float = -18.0,
    default_duration_seconds: float = 1.0,
    dry_run: bool = False,
    overwrite: bool = False,
) -> tuple[Path, ...]:
    """Synthesize placeholder WAV files into *output_dir* for every missing media clip."""
    return generate_missing_audio_report(
        session,
        output_dir,
        mode=mode,
        frequency_hz=frequency_hz,
        gain_db=gain_db,
        default_duration_seconds=default_duration_seconds,
        dry_run=dry_run,
        overwrite=overwrite,
    ).created_files


def check_song_archive(source: str | Path | bytes, *, check_crc: bool = True) -> SongArchiveCheckResult:
    """Validate a ``.song`` archive's ZIP structure, CRC integrity, and required entries."""
    return verify_song_archive(source, check_crc=check_crc)

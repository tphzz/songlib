"""Media-pool relink and asset hygiene auditing for ``.song`` sessions (L2R)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

from .._core.io import is_unsafe_local_path
from .._core.models import (
    SongMediaClip,
    SongRelinkIssue,
    SongRelinkReport,
    SongSessionLike,
)


def _index_search_dirs(search_dirs: Sequence[str | Path]) -> dict[str, list[str]]:
    by_name: dict[str, list[str]] = defaultdict(list)
    for raw_dir in search_dirs:
        p = Path(raw_dir)
        if is_unsafe_local_path(p) or not p.is_dir():
            continue
        for candidate in p.rglob("*"):
            if candidate.is_file():
                by_name[candidate.name.lower()].append(str(candidate))
    return by_name


def _is_under_song_dir(file_path: Path, song_dir: Path | None) -> bool:
    if song_dir is None:
        return True
    try:
        file_path.resolve(strict=False).relative_to(song_dir.resolve(strict=False))
        return True
    except ValueError:
        return False


def _referenced_clip_ids(session: SongSessionLike) -> set[str]:
    used: set[str] = set()
    for trk in session.tracks:
        for ev in trk.events:
            if ev.clip_id:
                used.add(ev.clip_id)
        for layer in trk.layers:
            for ev in layer.events:
                if ev.clip_id:
                    used.add(ev.clip_id)
    return used


def _audit_single_clip(
    clip: SongMediaClip,
    *,
    song_dir: Path | None,
    used_ids: set[str],
    index: dict[str, list[str]],
) -> tuple[bool, bool, bool, list[SongRelinkIssue]]:
    """Return ``(resolved, external, unused, issues)`` for one audio media clip."""
    issues: list[SongRelinkIssue] = []
    unused = bool(clip.media_id and clip.media_id not in used_ids and clip.use_count <= 0)
    if unused:
        issues.append(
            SongRelinkIssue(
                media_id=clip.media_id,
                filename=Path(clip.file_path or clip.media_id).name,
                reference_path=clip.file_path or clip.raw_url,
                status="unused",
            )
        )
    if not clip.file_path:
        return False, False, unused, issues

    ref = Path(clip.file_path)
    fname = ref.name
    exists = (not is_unsafe_local_path(ref)) and ref.is_file()
    if exists:
        is_ext = not _is_under_song_dir(ref, song_dir)
        if is_ext:
            issues.append(
                SongRelinkIssue(
                    media_id=clip.media_id,
                    filename=fname,
                    reference_path=clip.file_path,
                    status="external",
                    resolved_path=str(ref),
                )
            )
        return True, is_ext, unused, issues

    # Check Media/ folder alongside song before falling back to search_dirs
    if song_dir is not None:
        media_cand = song_dir / "Media" / fname
        if media_cand.is_file():
            return True, False, unused, issues

    cands = tuple(sorted(index.get(fname.lower(), ())))
    issues.append(
        SongRelinkIssue(
            media_id=clip.media_id,
            filename=fname,
            reference_path=clip.file_path,
            status="missing",
            resolved_path=cands[0] if len(cands) == 1 else None,
            candidates=cands,
        )
    )
    return False, False, unused, issues


def audit_media_pool(
    session: SongSessionLike,
    *,
    search_dirs: Sequence[str | Path] = (),
) -> SongRelinkReport:
    """Audit audio references in ``Song/mediapool.xml`` for missing, external, or unused clips."""
    song_dir = Path(session.source_path).parent if session.source_path else None
    used_ids = _referenced_clip_ids(session)
    dirs: list[str | Path] = list(search_dirs)
    if song_dir is not None and (song_dir / "Media").is_dir():
        dirs.append(song_dir / "Media")
    index = _index_search_dirs(dirs)

    audio_clips = [c for c in session.media if c.file_path is not None]
    resolved_count = 0
    missing_count = 0
    external_count = 0
    unused_count = 0
    issues: list[SongRelinkIssue] = []

    for clip in audio_clips:
        ok, is_ext, is_unused, clip_issues = _audit_single_clip(
            clip, song_dir=song_dir, used_ids=used_ids, index=index
        )
        if ok:
            resolved_count += 1
        else:
            missing_count += 1
        if is_ext:
            external_count += 1
        if is_unused:
            unused_count += 1
        issues.extend(clip_issues)

    return SongRelinkReport(
        song_path=session.source_path,
        total_clips=len(audio_clips),
        resolved_count=resolved_count,
        missing_count=missing_count,
        external_count=external_count,
        unused_count=unused_count,
        issues=tuple(issues),
    )

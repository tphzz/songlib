"""Validated offline ``.song`` patch writer helpers (L4)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Collection, Sequence
from pathlib import Path

from ._core.archive import verify_song_archive
from ._core.io import atomic_write_bytes, is_unsafe_local_path
from ._core.models import SongCorruptFileError, SongError, SongPatchResult, SongValidationError
from ._parsing.parser import parse_song_bytes
from ._patching.document import SongBuffer
from .patch_builder import SongPatchBuilder


def _unexpected_round_trip_warnings(
    warnings: tuple[str, ...],
    *,
    baseline_bytes: bytes | None = None,
    baseline_warnings: Sequence[str] | None = None,
    changed_entries: Collection[str] = (),
) -> list[str]:
    if not warnings:
        return []
    if baseline_warnings is not None:
        base_counts = Counter(baseline_warnings)
    elif baseline_bytes is not None:
        try:
            base_counts = Counter(parse_song_bytes(baseline_bytes).warnings)
        except SongError as exc:
            raise SongCorruptFileError(f"Failed to parse baseline .song while verifying warnings: {exc}") from exc
    else:
        return list(warnings)
    changed = tuple(e for e in changed_entries if e)
    unexpected: list[str] = []
    for warning in warnings:
        if any(entry in warning for entry in changed):
            unexpected.append(warning)
        elif base_counts[warning] > 0:
            base_counts[warning] -= 1
        else:
            unexpected.append(warning)
    return unexpected


def verify_song_round_trip(
    raw_bytes: bytes,
    *,
    baseline_bytes: bytes | None = None,
    baseline_warnings: Sequence[str] | None = None,
    changed_entries: Collection[str] = (),
) -> None:
    """Validate ZIP/CRC integrity and round-trip XML/UBJSON parseability.

    When *baseline_bytes* or *baseline_warnings* is provided, pre-existing parse
    warnings on unmodified entries are tolerated while any newly introduced warning
    or warning on *changed_entries* raises :class:`SongCorruptFileError`.
    """
    check = verify_song_archive(raw_bytes, check_crc=True)
    if not check.is_valid:
        raise SongCorruptFileError(f"Patched .song failed archive verification: {'; '.join(check.errors)}")
    parsed = parse_song_bytes(raw_bytes)
    unexpected = _unexpected_round_trip_warnings(
        parsed.warnings,
        baseline_bytes=baseline_bytes,
        baseline_warnings=baseline_warnings,
        changed_entries=changed_entries,
    )
    if unexpected:
        raise SongCorruptFileError(f"Patched .song failed round-trip parse: {'; '.join(unexpected)}")


def build_offline_song_bytes(
    template_bytes: bytes,
    builder_or_fn: SongPatchBuilder | Callable[[SongPatchBuilder], None],
    *,
    source_path: str | None = None,
    verify: bool = True,
) -> SongPatchResult:
    """Apply *builder_or_fn* to *template_bytes* and optionally verify round-trip parseability."""
    buf = SongBuffer.from_bytes(template_bytes, source_path=source_path)
    if isinstance(builder_or_fn, SongPatchBuilder):
        builder = builder_or_fn
    else:
        builder = SongPatchBuilder()
        builder_or_fn(builder)
    result = builder.apply(buf)
    if verify:
        verify_song_round_trip(
            result.output_bytes,
            baseline_bytes=template_bytes,
            changed_entries=result.changed_entries,
        )
    return result


def write_offline_song(
    template_path: str | Path,
    dest_path: str | Path,
    builder_or_fn: SongPatchBuilder | Callable[[SongPatchBuilder], None],
    *,
    overwrite_source: bool = False,
    verify: bool = True,
) -> SongPatchResult:
    """Apply offline patches to *template_path* and atomically write the result to *dest_path*."""
    src = Path(template_path)
    dst = Path(dest_path)
    if is_unsafe_local_path(src) or is_unsafe_local_path(dst):
        raise SongValidationError(f"Refusing unsafe or network path: src={src}, dst={dst}")
    if not overwrite_source and src.resolve(strict=False) == dst.resolve(strict=False):
        raise SongValidationError(
            f"Refusing to overwrite source .song in place (pass overwrite_source=True): {dst}"
        )
    buf = SongBuffer.from_file(src)
    result = build_offline_song_bytes(buf.to_bytes(), builder_or_fn, source_path=str(src), verify=verify)
    atomic_write_bytes(dst, result.output_bytes)
    return result

"""Validated offline ``.song`` patch writer helpers (L4)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ._core.archive import verify_song_archive
from ._core.io import atomic_write_bytes, is_unsafe_local_path
from ._core.models import SongCorruptFileError, SongPatchResult, SongValidationError
from ._parsing.parser import parse_song_bytes
from ._patching.document import SongBuffer
from .patch_builder import SongPatchBuilder


def verify_song_round_trip(raw_bytes: bytes) -> None:
    """Validate ZIP/CRC integrity and round-trip XML/UBJSON parseability."""
    check = verify_song_archive(raw_bytes, check_crc=True)
    if not check.is_valid:
        raise SongCorruptFileError(f"Patched .song failed archive verification: {'; '.join(check.errors)}")
    parsed = parse_song_bytes(raw_bytes)
    if parsed.warnings:
        raise SongCorruptFileError(f"Patched .song failed round-trip parse: {'; '.join(parsed.warnings)}")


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
        verify_song_round_trip(result.output_bytes)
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

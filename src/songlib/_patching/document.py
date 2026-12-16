"""In-memory mutable ``.song`` archive buffer with lossless ZIP rewrites (L3)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from .._core.archive import (
    SongArchive,
    normalize_zip_member_name,
    write_archive_with_replacements,
)
from .._core.io import atomic_write_bytes, is_unsafe_local_path, read_file_bounded
from .._core.models import SongNotFoundError, SongValidationError
from .._parsing.parser import ParsedSongSession, parse_song_bytes

_default_session_cls: Callable[..., Any] | None = None


def set_default_session_cls(cls: Callable[..., Any]) -> None:
    """Register the L5 ``SongSession`` wrapper class used by :meth:`SongBuffer.parse`."""
    global _default_session_cls
    _default_session_cls = cls


class SongBuffer:
    """Mutable in-memory ``.song`` buffer preserving all untouched ZIP entries byte-identically."""

    def __init__(self, raw_bytes: bytes, *, source_path: str | None = None) -> None:
        self._archive = SongArchive(raw_bytes, source_path=source_path)
        self._replacements: dict[str, bytes] = {}
        self._removals: set[str] = set()

    @classmethod
    def from_file(cls, path: str | Path) -> SongBuffer:
        p = Path(path)
        return cls(read_file_bounded(p, label="Song file"), source_path=str(p))

    @classmethod
    def from_bytes(cls, data: bytes, *, source_path: str | None = None) -> SongBuffer:
        return cls(data, source_path=source_path)

    @property
    def source_path(self) -> str | None:
        return self._archive.source_path

    @property
    def changed_entries(self) -> tuple[str, ...]:
        return tuple(sorted(set(self._replacements) | self._removals))

    def has_entry(self, entry_name: str) -> bool:
        norm = normalize_zip_member_name(entry_name)
        if norm in self._removals:
            return False
        return norm in self._replacements or self._archive.has(norm)

    def list_entries(self) -> tuple[str, ...]:
        names = [n for n in self._archive.names if n not in self._removals]
        existing = set(names)
        for added in sorted(self._replacements):
            if added not in existing:
                names.append(added)
        return tuple(names)

    def read_bytes(self, entry_name: str) -> bytes:
        norm = normalize_zip_member_name(entry_name)
        if norm in self._removals:
            raise SongNotFoundError(f"Archive entry was removed: {norm}")
        if norm in self._replacements:
            return self._replacements[norm]
        return self._archive.read_bytes(norm)

    def read_text(self, entry_name: str) -> str:
        return self.read_bytes(entry_name).decode("utf-8", errors="replace")

    def write_bytes(self, entry_name: str, payload: bytes) -> None:
        norm = normalize_zip_member_name(entry_name)
        self._removals.discard(norm)
        self._replacements[norm] = bytes(payload)

    def write_text(self, entry_name: str, text: str) -> None:
        self.write_bytes(entry_name, text.encode("utf-8"))

    def remove_entry(self, entry_name: str) -> None:
        norm = normalize_zip_member_name(entry_name)
        if norm == "Song/song.xml":
            raise SongValidationError("Cannot remove required entry 'Song/song.xml'")
        self._replacements.pop(norm, None)
        if self._archive.has(norm):
            self._removals.add(norm)

    def to_bytes(self) -> bytes:
        if not self._replacements and not self._removals:
            return self._archive.raw_bytes
        return write_archive_with_replacements(
            self._archive.raw_bytes,
            replacements=self._replacements,
            removals=self._removals,
        )

    def save(self, dest_path: str | Path, *, overwrite_source: bool = False) -> Path:
        """Atomically write the patched ``.song`` archive to *dest_path*."""
        dst = Path(dest_path)
        if is_unsafe_local_path(dst):
            raise SongValidationError(f"Refusing to write unsafe or network path: {dst}")
        if not overwrite_source and self._archive.source_path:
            src_res = Path(self._archive.source_path).resolve(strict=False)
            if src_res == dst.resolve(strict=False):
                raise SongValidationError(
                    f"Refusing to overwrite source .song in place (pass overwrite_source=True): {dst}"
                )
        atomic_write_bytes(dst, self.to_bytes())
        return dst

    def parse_raw(self) -> ParsedSongSession:
        return parse_song_bytes(self.to_bytes(), source_path=self._archive.source_path)

    def parse(self) -> Any:
        raw_session = self.parse_raw()
        if _default_session_cls is not None:
            return _default_session_cls(raw_session)
        return raw_session

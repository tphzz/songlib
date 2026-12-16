"""ZIP container reader, validator, and lossless rewriter for ``.song`` archives (L1)."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import io
from pathlib import Path, PurePosixPath
import threading
import zipfile
import zlib

from .io import MAX_SONG_FILE_BYTES, read_file_bounded
from .models import (
    SongArchiveCheckResult,
    SongCorruptFileError,
    SongNotFoundError,
    SongValidationError,
)

MAX_MEMBER_BYTES = 128 * 1024 * 1024
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 50_000
REQUIRED_SONG_ENTRIES: tuple[str, ...] = ("Song/song.xml",)
RECOMMENDED_SONG_ENTRIES: tuple[str, ...] = ("metainfo.xml", "Devices/audiomixer.xml")


def sha256_bytes(data: bytes) -> str:
    """Return the lowercase hex SHA-256 digest of *data*."""
    return hashlib.sha256(data).hexdigest()


def normalize_zip_member_name(name: str) -> str:
    """Validate and normalize a POSIX ZIP member path, rejecting traversal, absolute, or dot paths."""
    if not name or "\x00" in name:
        raise SongValidationError(f"Invalid archive member name: {name!r}")
    if name.startswith(("/", "\\")):
        raise SongValidationError(f"Absolute archive member path is forbidden: {name!r}")
    cleaned = name.replace("\\", "/")
    if cleaned.endswith("/"):
        cleaned = cleaned.rstrip("/")
    if not cleaned:
        raise SongValidationError(f"Invalid archive member name: {name!r}")
    parts = PurePosixPath(cleaned).parts
    if not parts:
        raise SongValidationError(f"Invalid archive member name: {name!r}")
    if any(part in ("..", ".", "") or ":" in part for part in parts):
        raise SongValidationError(f"Unsafe archive member path: {name!r}")
    return "/".join(parts)


def is_song_archive(source: str | Path | bytes) -> bool:
    """Return True if *source* is a readable ZIP archive containing ``Song/song.xml``."""
    try:
        raw = bytes(source) if isinstance(source, (bytes, bytearray, memoryview)) else read_file_bounded(source)
        with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
            names = set(zf.namelist())
        return "Song/song.xml" in names
    except (OSError, zipfile.BadZipFile, SongValidationError, SongCorruptFileError):
        return False


def _read_bounded_member(
    zf: zipfile.ZipFile,
    member: str | zipfile.ZipInfo,
    *,
    max_bytes: int = MAX_MEMBER_BYTES,
) -> bytes:
    if isinstance(member, zipfile.ZipInfo):
        info = member
        name = info.filename
    else:
        name = member
        try:
            info = zf.getinfo(name)
        except KeyError as exc:
            raise SongNotFoundError(f"Archive entry not found: {name}") from exc
    if info.file_size > max_bytes:
        raise SongCorruptFileError(f"Archive entry exceeds {max_bytes} byte limit: {name}")
    try:
        with zf.open(info, "r") as fh:
            data = fh.read(max_bytes + 1)
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError, OSError) as exc:
        raise SongCorruptFileError(f"Corrupt or unreadable archive entry {name}: {exc}") from exc
    if len(data) > max_bytes:
        raise SongCorruptFileError(f"Decompressed entry exceeds {max_bytes} byte limit: {name}")
    return data


def _verify_members_bounded(
    zf: zipfile.ZipFile,
    infos: list[zipfile.ZipInfo],
    *,
    check_crc: bool,
    errors: list[str],
) -> None:
    total_uncompressed = 0
    seen_norm: set[str] = set()
    for info in infos:
        if info.file_size > MAX_MEMBER_BYTES:
            errors.append(f"Member exceeds safety ceiling ({info.file_size} B): {info.filename}")
            continue
        if info.is_dir() or info.filename.endswith("\\"):
            continue
        try:
            norm = normalize_zip_member_name(info.filename)
        except SongValidationError as exc:
            errors.append(str(exc))
            continue
        if norm in seen_norm:
            errors.append(f"Duplicate archive entry: {norm}")
            continue
        seen_norm.add(norm)
        if check_crc:
            try:
                remaining = max(0, MAX_ARCHIVE_UNCOMPRESSED_BYTES - total_uncompressed)
                data = _read_bounded_member(zf, info, max_bytes=min(MAX_MEMBER_BYTES, remaining))
                total_uncompressed += len(data)
            except (SongCorruptFileError, zipfile.BadZipFile, OSError) as exc:
                errors.append(f"CRC or size violation in {info.filename}: {exc}")
                break


def verify_song_archive(
    source: str | Path | bytes,
    *,
    check_crc: bool = True,
) -> SongArchiveCheckResult:
    """Validate ZIP integrity, bounded decompression limits, member safety, and required entries."""
    try:
        raw = bytes(source) if isinstance(source, (bytes, bytearray, memoryview)) else read_file_bounded(source)
    except (OSError, SongValidationError, SongCorruptFileError) as exc:
        return SongArchiveCheckResult(is_valid=False, entry_count=0, errors=(str(exc),))

    errors: list[str] = []
    warnings: list[str] = []
    missing_req: list[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ARCHIVE_MEMBERS:
                errors.append(f"Archive has {len(infos)} members (limit {MAX_ARCHIVE_MEMBERS})")
            names = {info.filename for info in infos}
            for req in REQUIRED_SONG_ENTRIES:
                if req not in names:
                    missing_req.append(req)
            for rec in RECOMMENDED_SONG_ENTRIES:
                if rec not in names:
                    warnings.append(f"Recommended entry missing: {rec}")
            if not errors:
                _verify_members_bounded(zf, infos, check_crc=check_crc, errors=errors)
    except zipfile.BadZipFile as exc:
        return SongArchiveCheckResult(is_valid=False, entry_count=0, errors=(f"Corrupt ZIP: {exc}",))

    if missing_req:
        errors.append(f"Missing required entries: {', '.join(missing_req)}")
    return SongArchiveCheckResult(
        is_valid=not errors,
        entry_count=len(infos),
        missing_required=tuple(missing_req),
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


def read_archive_text(raw_bytes: bytes, entry_name: str) -> str | None:
    """Read a UTF-8 text entry from raw ``.song`` bytes, or ``None`` if absent."""
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        if entry_name not in zf.namelist():
            return None
        return _read_bounded_member(zf, entry_name).decode("utf-8", errors="replace")


def write_archive_with_replacements(
    raw_bytes: bytes,
    *,
    replacements: Mapping[str, bytes] | None = None,
    removals: frozenset[str] | set[str] | tuple[str, ...] = (),
) -> bytes:
    """Rebuild a ``.song`` ZIP archive preserving untouched entries with bounded safety limits."""
    rep_map: dict[str, bytes] = {}
    if replacements:
        for k, v in replacements.items():
            rep_map[normalize_zip_member_name(k)] = bytes(v)
    drop_set = {normalize_zip_member_name(k) for k in removals}
    overlap = set(rep_map) & drop_set
    if overlap:
        raise SongValidationError(f"Entries cannot be both replaced and removed: {sorted(overlap)}")

    out_buf = io.BytesIO()
    written: set[str] = set()
    total_bytes = 0
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as src_zf:
            infos = src_zf.infolist()
            if len(infos) > MAX_ARCHIVE_MEMBERS:
                raise SongCorruptFileError(f"Archive exceeds member limit ({MAX_ARCHIVE_MEMBERS})")
            with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as dst_zf:
                for info in infos:
                    name = info.filename
                    if name in drop_set:
                        continue
                    if name in rep_map:
                        payload = rep_map[name]
                        written.add(name)
                    elif info.is_dir():
                        payload = b""
                    else:
                        remaining = max(0, MAX_ARCHIVE_UNCOMPRESSED_BYTES - total_bytes)
                        payload = _read_bounded_member(src_zf, name, max_bytes=min(MAX_MEMBER_BYTES, remaining))
                    total_bytes += len(payload)
                    if total_bytes > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                        raise SongCorruptFileError("Archive exceeds cumulative uncompressed byte limit")
                    new_info = zipfile.ZipInfo(name, date_time=info.date_time)
                    new_info.compress_type = info.compress_type
                    new_info.external_attr = info.external_attr
                    dst_zf.writestr(new_info, payload)
                for name, payload in sorted(rep_map.items()):
                    if name not in written:
                        total_bytes += len(payload)
                        if total_bytes > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                            raise SongCorruptFileError("Archive exceeds cumulative uncompressed byte limit")
                        dst_zf.writestr(name, payload, compress_type=zipfile.ZIP_DEFLATED)
    except zipfile.BadZipFile as exc:
        raise SongCorruptFileError(f"Cannot rewrite corrupt .song archive: {exc}") from exc
    return out_buf.getvalue()


class SongArchive:
    """In-memory read-only accessor over a ``.song`` ZIP archive."""

    def __init__(self, raw_bytes: bytes, *, source_path: str | None = None) -> None:
        if len(raw_bytes) > MAX_SONG_FILE_BYTES:
            raise SongCorruptFileError(f"Archive exceeds {MAX_SONG_FILE_BYTES} byte limit")
        self._raw = bytes(raw_bytes)
        self._source_path = source_path
        self._lock = threading.Lock()
        try:
            zf = zipfile.ZipFile(io.BytesIO(self._raw), "r")
            infos = zf.infolist()
            if len(infos) > MAX_ARCHIVE_MEMBERS:
                zf.close()
                raise SongCorruptFileError(f"Archive exceeds member limit ({MAX_ARCHIVE_MEMBERS})")
            self._zf = zf
            self._names: tuple[str, ...] = tuple(info.filename for info in infos)
            self._sizes: dict[str, int] = {info.filename: info.file_size for info in infos}
        except zipfile.BadZipFile as exc:
            raise SongCorruptFileError(f"Not a valid .song ZIP archive: {exc}") from exc
        self._name_set: frozenset[str] = frozenset(self._names)

    @classmethod
    def from_file(cls, path: str | Path) -> SongArchive:
        p = Path(path)
        return cls(read_file_bounded(p, label="Song file"), source_path=str(p))

    @property
    def raw_bytes(self) -> bytes:
        return self._raw

    @property
    def source_path(self) -> str | None:
        return self._source_path

    @property
    def names(self) -> tuple[str, ...]:
        return self._names

    def has(self, entry_name: str) -> bool:
        return entry_name in self._name_set

    def size_of(self, entry_name: str) -> int:
        if entry_name not in self._sizes:
            raise SongNotFoundError(f"Archive entry not found: {entry_name}")
        return self._sizes[entry_name]

    def read_bytes(self, entry_name: str) -> bytes:
        if entry_name not in self._name_set:
            raise SongNotFoundError(f"Archive entry not found: {entry_name}")
        with self._lock:
            return _read_bounded_member(self._zf, entry_name)

    def read_bytes_or_none(self, entry_name: str) -> bytes | None:
        if entry_name not in self._name_set:
            return None
        return self.read_bytes(entry_name)

    def read_text(self, entry_name: str) -> str:
        return self.read_bytes(entry_name).decode("utf-8", errors="replace")

    def read_text_or_none(self, entry_name: str) -> str | None:
        raw = self.read_bytes_or_none(entry_name)
        return raw.decode("utf-8", errors="replace") if raw is not None else None

    def entries_under(self, prefix: str, *, suffix: str = "") -> tuple[str, ...]:
        low_suffix = suffix.lower()
        return tuple(
            n for n in self._names
            if n.startswith(prefix) and (not low_suffix or n.lower().endswith(low_suffix))
        )

    def entry_hashes(self) -> dict[str, tuple[int, str]]:
        """Return ``{entry_name: (byte_size, sha256_hex)}`` for all non-directory entries."""
        out: dict[str, tuple[int, str]] = {}
        total_bytes = 0
        with self._lock:
            for info in self._zf.infolist():
                if info.is_dir() or info.filename.endswith("\\"):
                    continue
                remaining = max(0, MAX_ARCHIVE_UNCOMPRESSED_BYTES - total_bytes)
                data = _read_bounded_member(self._zf, info, max_bytes=min(MAX_MEMBER_BYTES, remaining))
                total_bytes += len(data)
                if total_bytes > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                    raise SongCorruptFileError("Archive exceeds cumulative uncompressed byte limit")
                out[info.filename] = (len(data), sha256_bytes(data))
        return out

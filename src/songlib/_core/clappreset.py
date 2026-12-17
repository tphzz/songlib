"""Fender Studio Pro / Studio One ``.clappreset`` (``ClPr``) container codec (L1)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
import struct
from typing import Any

from .models import SongCorruptFileError, SongValidationError
from .units import normalize_preset_class_id

CLAPPRESET_MAGIC = b"ClPr"
CLAPPRESET_PREFIX_SIZE = 12
_MAX_CLAPPRESET_HEADER_BYTES = 1024 * 1024  # 1 MiB safety bound


@dataclass(frozen=True, slots=True)
class ClapPreset:
    """Parsed Fender Studio Pro / Studio One ``.clappreset`` (``ClPr``) container."""

    version: int
    clap_id: str
    class_id: str
    state_bytes: bytes
    raw_bytes: bytes
    extra_header: tuple[tuple[str, Any], ...] = ()

    def with_state(self, new_state: bytes) -> ClapPreset:
        """Return a new :class:`ClapPreset` with the raw CLAP plugin state replaced."""
        extra = dict(self.extra_header) if self.extra_header else None
        rebuilt = build_clappreset(
            self.clap_id,
            self.class_id,
            new_state,
            version=self.version,
            extra_header=extra,
        )
        return parse_clappreset(rebuilt)


def parse_clappreset(data: bytes) -> ClapPreset:
    """Parse a binary ``.clappreset`` (``ClPr``) buffer into a :class:`ClapPreset`."""
    if len(data) < CLAPPRESET_PREFIX_SIZE:
        raise SongCorruptFileError(f"Truncated .clappreset header ({len(data)} bytes)")
    if data[:4] != CLAPPRESET_MAGIC:
        raise SongCorruptFileError(f"Invalid .clappreset magic: {data[:4]!r}")

    version, header_len = struct.unpack_from("<II", data, 4)
    if header_len == 0 or header_len > _MAX_CLAPPRESET_HEADER_BYTES:
        raise SongCorruptFileError(f"Invalid .clappreset JSON header length: {header_len}")
    header_end = CLAPPRESET_PREFIX_SIZE + header_len
    if header_end > len(data):
        raise SongCorruptFileError(
            f"Truncated .clappreset JSON header (expected {header_len} bytes, got {len(data) - CLAPPRESET_PREFIX_SIZE})"
        )

    try:
        header_text = data[CLAPPRESET_PREFIX_SIZE:header_end].decode("utf-8")
        header_obj = json.loads(header_text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SongCorruptFileError(f"Malformed .clappreset JSON header: {exc}") from exc

    if not isinstance(header_obj, dict):
        raise SongCorruptFileError("Expected JSON object in .clappreset header")
    clap_id = header_obj.get("clapId")
    class_id = header_obj.get("classId")
    if not isinstance(clap_id, str) or not clap_id.strip():
        raise SongCorruptFileError("Missing or invalid string 'clapId' in .clappreset header")
    if not isinstance(class_id, str) or not class_id.strip():
        raise SongCorruptFileError("Missing or invalid string 'classId' in .clappreset header")

    extra = tuple((str(k), v) for k, v in header_obj.items() if k not in ("clapId", "classId"))
    return ClapPreset(
        version=int(version),
        clap_id=clap_id,
        class_id=class_id,
        state_bytes=bytes(data[header_end:]),
        raw_bytes=bytes(data),
        extra_header=extra,
    )


def build_clappreset(
    clap_id: str,
    class_id: str,
    state_bytes: bytes,
    *,
    version: int = 1,
    extra_header: Mapping[str, Any] | None = None,
) -> bytes:
    """Serialize a Fender Studio Pro / Studio One ``.clappreset`` (``ClPr``) container."""
    if not isinstance(clap_id, str) or not clap_id.strip():
        raise SongValidationError(f"CLAP preset clap_id must be a non-empty string, got {clap_id!r}")
    if isinstance(version, bool) or not isinstance(version, int) or not (0 <= version <= 0xFFFFFFFF):
        raise SongValidationError(f"CLAP preset version must be a uint32 integer, got {version!r}")

    uid32 = normalize_preset_class_id(class_id)
    header_obj: dict[str, Any] = {"clapId": clap_id, "classId": uid32}
    if extra_header is not None:
        for key, val in extra_header.items():
            if not isinstance(key, str):
                raise SongValidationError(f"CLAP preset extra_header keys must be strings, got {key!r}")
            if key in ("clapId", "classId"):
                raise SongValidationError(f"extra_header cannot override reserved key {key!r}")
            header_obj[key] = val

    try:
        header_text = json.dumps(header_obj, indent="\t", ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise SongValidationError(f"CLAP preset header is not JSON-serializable: {exc}") from exc
    header_bytes = header_text.replace("\n", "\r\n").encode("utf-8")
    if len(header_bytes) > _MAX_CLAPPRESET_HEADER_BYTES:
        raise SongValidationError(f"CLAP preset JSON header exceeds safety limit ({len(header_bytes)} bytes)")

    return CLAPPRESET_MAGIC + struct.pack("<II", version, len(header_bytes)) + header_bytes + bytes(state_bytes)

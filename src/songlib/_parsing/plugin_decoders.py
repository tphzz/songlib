"""Plugin preset decoders for PreSonus stock devices, VST3 ``.vstpreset``, and CLAP ``.clappreset`` blobs (L2R)."""

from __future__ import annotations

from typing import Any

from .._core.archive import sha256_bytes
from .._core.models import SongCorruptFileError
from .._core.vstpreset import read_preset_settings


def _coerce_scalar(value: Any) -> Any:
    if isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "false"):
            return low == "true"
        try:
            return int(value) if value.isdigit() else float(value)
        except ValueError:
            return value
    return value


def decode_preset_bytes(raw: bytes) -> tuple[str, dict[str, Any], str]:
    """Decode raw preset bytes into ``(preset_format, parameters_dict, sha256_hex)``."""
    digest = sha256_bytes(raw)
    try:
        fmt, params = read_preset_settings(raw)
    except SongCorruptFileError:
        return "corrupt", {}, digest
    if fmt in ("vstpreset", "clappreset"):
        return fmt, dict(params), digest
    normalized = {k: _coerce_scalar(v) for k, v in params.items()}
    return fmt, normalized, digest

"""Unit conversions, URL normalization, pan/gain codecs, and formatting helpers (L1)."""

from __future__ import annotations

import math
import re
import struct

from .models import (
    STOCK_PRESONUS_PLUGINS,
    VOL_ENV_PER_GAIN,
    SongValidationError,
)


def gain_from_db(db: float) -> float:
    """Convert decibels to linear gain (values <= -144 dB clamp to 0.0)."""
    if not math.isfinite(db):
        if db == float("-inf"):
            return 0.0
        raise SongValidationError(f"Invalid decibel value: {db!r}")
    if db <= -144.0:
        return 0.0
    return float(10.0 ** (db / 20.0))


def db_from_gain(gain: float) -> float | None:
    """Convert linear gain to decibels, returning ``None`` for silence (<= 0)."""
    if not math.isfinite(gain) or gain <= 0.0:
        return None
    return round(20.0 * math.log10(gain), 2)


def pan_from_stored(stored: float) -> float:
    """Convert Studio One stored pan (1.0=L, 0.5=C, 0.0=R) to user pan (-1.0=L..+1.0=R)."""
    return round(1.0 - 2.0 * stored, 6)


def pan_to_stored(pan: float) -> float:
    """Convert user pan (-1.0=L, 0.0=C, +1.0=R) to Studio One stored pan (1.0=L..0.0=R)."""
    if not math.isfinite(pan) or not (-1.0 <= pan <= 1.0):
        raise SongValidationError(f"Pan must be between -1.0 (L) and +1.0 (R), got {pan!r}")
    return (1.0 - float(pan)) / 2.0


def format_s1_float32(value: float) -> str:
    """Format a float matching Studio One's XML float32 style (``"0"``/``"1"`` shorthand)."""
    if not math.isfinite(value):
        raise SongValidationError(f"Non-finite float cannot be formatted for Studio One XML: {value!r}")
    try:
        f32 = struct.unpack("<f", struct.pack("<f", float(value)))[0]
    except OverflowError as exc:
        raise SongValidationError(f"Float out of float32 range for Studio One XML: {value!r}") from exc
    if f32 == 0.0:
        return "0"
    if f32 == 1.0:
        return "1"
    text = f"{f32:.7g}"
    return "0" if text == "-0" else text


def env_from_gain(gain: float) -> float:
    """Convert linear channel gain into Studio One ``.envelopex`` fader automation value."""
    if not math.isfinite(gain) or gain < 0.0:
        raise SongValidationError(f"Gain must be finite and non-negative, got {gain!r}")
    return float(gain * VOL_ENV_PER_GAIN)


def gain_from_env(env_value: float) -> float:
    """Convert Studio One ``.envelopex`` fader automation value back to linear gain."""
    if not math.isfinite(env_value) or env_value <= 0.0:
        return 0.0
    return float(env_value / VOL_ENV_PER_GAIN)


def env_from_db(db: float) -> float:
    """Convert decibels directly to Studio One ``.envelopex`` fader automation value."""
    return env_from_gain(gain_from_db(db))


def file_url_to_path(url: str | None) -> str | None:
    """Decode a Studio One ``file:///...`` URL to a native local path string.

    Fender Studio Pro / Studio One stores literal unencoded UTF-8 paths after
    ``file:///`` (never percent-decoding ``%20`` sequences on open).
    """
    if not url:
        return None
    if not url.startswith("file://"):
        return url
    raw = url[len("file://") :]
    if raw.startswith("/") and len(raw) >= 3 and raw[1].isascii() and raw[1].isalpha() and raw[2] == ":":
        return raw[1:]
    return raw


def path_to_file_url(path: str) -> str:
    """Encode a POSIX or Windows path into a Studio One ``file:///...`` URL.

    Fender Studio Pro / Studio One writes literal unencoded UTF-8 paths after
    ``file:///`` (without RFC 3986 percent-encoding of spaces or Unicode
    characters; XML serialization escapes ``&``, ``<``, ``>``, and quotes).
    """
    norm = path.replace("\\", "/")
    if len(norm) >= 2 and norm[0].isascii() and norm[0].isalpha() and norm[1] == ":":
        return "file:///" + norm
    if norm.startswith("/"):
        return "file://" + norm
    return "file:///" + norm


def classify_plugin_format(
    name: str,
    class_id: str,
    *,
    preset_type: str | None = None,
    sub_category: str | None = None,
) -> str:
    """Classify a Studio One insert plugin as ``Stock``, ``CLAP``, ``VST2``, ``VST3``, or ``AU``."""
    pt = (preset_type or "").strip().lower()
    sc_low = (sub_category or "").strip().lower()
    if pt == "clappreset" or sc_low == "clap" or sc_low.startswith("clap/"):
        return "CLAP"
    if pt == "vstpreset" or sc_low == "vst3" or sc_low.startswith("vst3/"):
        return "VST3"
    if pt in ("fxp", "fxb") or sc_low == "vst2" or sc_low.startswith("vst2/"):
        return "VST2"
    if pt == "aupreset" or sc_low in ("au", "audiounit") or sc_low.startswith(("audiounit/", "au/")):
        return "AU"
    if pt == "dsppreset" or sc_low.startswith("(native)"):
        return "Stock"
    cid = class_id.strip().strip("{}").upper()
    if cid.startswith("565354"):  # ASCII "VST"
        return "VST2"
    if cid.startswith(("4155", "4175")):  # ASCII "AU"/"Au"
        return "AU"
    if name in STOCK_PRESONUS_PLUGINS:
        return "Stock"
    return "VST3" if cid else "Stock"


def normalize_color(color: str | None) -> str | None:
    """Convert a PreSonus ``AABBGGRR`` (or ``#RRGGBB``) color string to standard ``#rrggbb``.

    Fender Studio Pro / Studio One stores 8-hex-digit colors in ``AABBGGRR`` (ABGR) byte order
    (for example ``FF2A2AFF`` -> ``#ff2a2a``, ``FF2A72FF`` -> ``#ff722a``),
    and uses the sentinel ``\\ufff900000000`` for an unassigned/default channel color.
    """
    if not color:
        return None
    stripped = color.strip()
    if stripped.startswith("\ufff9") or stripped == "00000000":
        return None
    cleaned = stripped.lstrip("#")
    if len(cleaned) == 8 and all(c in "0123456789abcdefABCDEF" for c in cleaned):
        bb, gg, rr = cleaned[2:4], cleaned[4:6], cleaned[6:8]
        return f"#{rr}{gg}{bb}".lower()
    if len(cleaned) == 6 and all(c in "0123456789abcdefABCDEF" for c in cleaned):
        return "#" + cleaned.lower()
    return stripped


def rgb_to_presonus_color(color: str | None) -> str | None:
    """Convert a standard ``#RRGGBB`` hex color to PreSonus ``AABBGGRR`` (passing through 8-digit ABGR)."""
    if not color:
        return None
    stripped = color.strip()
    if stripped.startswith("\ufff9"):
        return stripped
    cleaned = stripped.lstrip("#")
    if len(cleaned) == 6 and all(c in "0123456789abcdefABCDEF" for c in cleaned):
        rr, gg, bb = cleaned[0:2], cleaned[2:4], cleaned[4:6]
        return f"FF{bb}{gg}{rr}".upper()
    if len(cleaned) == 8 and all(c in "0123456789abcdefABCDEF" for c in cleaned):
        return cleaned.upper()
    return stripped


def format_seconds_mmss(seconds: float) -> str:
    """Format *seconds* as ``M:SS.mmm`` for concise display."""
    sec = max(0.0, float(seconds))
    mins = int(sec // 60)
    rem = sec - mins * 60
    return f"{mins}:{rem:06.3f}"


_UNSAFE_SEGMENT_CHARS = re.compile(r'[/\\:\x00*?"<>|]+')
_HEX32_RE = re.compile(r"^[0-9A-Fa-f]{32}\Z")
_GUID_RE = re.compile(
    r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\Z"
)


def normalize_preset_class_id(class_id: str) -> str:
    """Normalize a braced/hyphenated GUID or 32-hex plugin UID into 32 uppercase hex characters."""
    if not isinstance(class_id, str):
        raise SongValidationError(f"Preset class_id must be a string, got {type(class_id).__name__}")
    stripped = class_id.strip()
    if stripped.startswith("{") or stripped.endswith("}"):
        if not (stripped.startswith("{") and stripped.endswith("}")):
            raise SongValidationError(
                f"Preset class_id has unbalanced braces: {class_id!r}"
            )
        inner = stripped[1:-1]
    else:
        inner = stripped
    if _HEX32_RE.match(inner):
        return inner.upper()
    if _GUID_RE.match(inner):
        return inner.replace("-", "").upper()
    raise SongValidationError(
        f"Preset class_id must be a 32-hex UID or standard GUID, got {class_id!r}"
    )


def sanitize_preset_segment(text: str, fallback: str = "item") -> str:
    """Sanitize a channel or plugin name into a single safe ZIP path component."""
    cleaned = _UNSAFE_SEGMENT_CHARS.sub("_", text).strip().strip(".")
    if not cleaned or cleaned in (".", ".."):
        return fallback
    return cleaned

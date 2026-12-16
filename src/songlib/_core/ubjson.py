"""UBJSON (PreSonus ``x-format``) codec for ``.musicx`` and ``.envelopex`` files (L1)."""

from __future__ import annotations

import math
import struct
from typing import Any

from .models import SongCorruptFileError, SongValidationError

MAX_UBJSON_DEPTH = 64
MAX_UBJSON_CONTAINER_ITEMS = 500_000
MAX_UBJSON_TOTAL_NODES = 1_000_000


class _UbjsonReader:
    """Bounds-checked cursor over a UBJSON byte buffer."""

    __slots__ = ("_buf", "_len", "_nodes", "_pos")

    def __init__(self, data: bytes) -> None:
        self._buf = memoryview(data)
        self._len = len(data)
        self._pos = 0
        self._nodes = 0

    def _bump_nodes(self) -> None:
        self._nodes += 1
        if self._nodes > MAX_UBJSON_TOTAL_NODES:
            raise SongCorruptFileError(f"UBJSON total node count exceeds safety limit ({MAX_UBJSON_TOTAL_NODES})")

    def _take(self, n: int) -> memoryview:
        if n < 0 or self._pos + n > self._len:
            raise SongCorruptFileError(f"Unexpected EOF in UBJSON stream at offset {self._pos}")
        chunk = self._buf[self._pos : self._pos + n]
        self._pos += n
        return chunk

    def _read_tag(self) -> int:
        while self._pos < self._len:
            b = self._buf[self._pos]
            self._pos += 1
            if b != 0x4E:  # 'N' (no-op)
                return b
        raise SongCorruptFileError(f"Unexpected EOF reading UBJSON tag at offset {self._pos}")

    def _read_int(self, tag: int) -> int:
        if tag == 0x69:  # 'i' int8
            return int(struct.unpack(">b", self._take(1))[0])
        if tag == 0x55:  # 'U' uint8
            return int(self._take(1)[0])
        if tag == 0x49:  # 'I' int16 BE
            return int(struct.unpack(">h", self._take(2))[0])
        if tag == 0x6C:  # 'l' int32 BE
            return int(struct.unpack(">i", self._take(4))[0])
        if tag == 0x4C:  # 'L' int64 BE
            return int(struct.unpack(">q", self._take(8))[0])
        raise SongCorruptFileError(f"Expected UBJSON integer length tag, got 0x{tag:02x}")

    def _read_string_body(self) -> str:
        length = self._read_int(self._read_tag())
        if length < 0:
            raise SongCorruptFileError(f"Negative UBJSON string length: {length}")
        return bytes(self._take(length)).decode("utf-8", errors="replace")

    def _read_array(self, depth: int) -> list[Any]:
        items: list[Any] = []
        elem_type: int | None = None
        count: int | None = None
        if self._pos < self._len and self._buf[self._pos] == 0x24:  # '$' typed container
            self._pos += 1
            elem_type = self._read_tag()
        if self._pos < self._len and self._buf[self._pos] == 0x23:  # '#' counted container
            self._pos += 1
            count = self._read_int(self._read_tag())
            if count < 0 or count > MAX_UBJSON_CONTAINER_ITEMS:
                raise SongCorruptFileError(f"UBJSON array count out of bounds: {count}")
        elif elem_type is not None:
            raise SongCorruptFileError("UBJSON typed array '$' must be followed by '#' count")
        if count is not None:
            for _ in range(count):
                tag = elem_type if elem_type is not None else self._read_tag()
                items.append(self.read_value(tag, depth + 1))
            return items
        while True:
            tag = self._read_tag()
            if tag == 0x5D:  # ']'
                return items
            if len(items) >= MAX_UBJSON_CONTAINER_ITEMS:
                raise SongCorruptFileError("UBJSON array exceeds safety item limit")
            items.append(self.read_value(tag, depth + 1))

    def _read_object(self, depth: int) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        val_type: int | None = None
        count: int | None = None
        if self._pos < self._len and self._buf[self._pos] == 0x24:
            self._pos += 1
            val_type = self._read_tag()
        if self._pos < self._len and self._buf[self._pos] == 0x23:
            self._pos += 1
            count = self._read_int(self._read_tag())
            if count < 0 or count > MAX_UBJSON_CONTAINER_ITEMS:
                raise SongCorruptFileError(f"UBJSON object count out of bounds: {count}")
        elif val_type is not None:
            raise SongCorruptFileError("UBJSON typed object '$' must be followed by '#' count")
        if count is not None:
            for _ in range(count):
                key = self._read_string_body()
                tag = val_type if val_type is not None else self._read_tag()
                obj[key] = self.read_value(tag, depth + 1)
            return obj
        while True:
            tag = self._read_tag()
            if tag == 0x7D:  # '}'
                return obj
            if len(obj) >= MAX_UBJSON_CONTAINER_ITEMS:
                raise SongCorruptFileError("UBJSON object exceeds safety item limit")
            key_len = self._read_int(tag)
            if key_len < 0:
                raise SongCorruptFileError(f"Negative UBJSON key length: {key_len}")
            key = bytes(self._take(key_len)).decode("utf-8", errors="replace")
            obj[key] = self.read_value(self._read_tag(), depth + 1)

    def read_value(self, tag: int, depth: int = 0) -> Any:
        self._bump_nodes()
        if depth > MAX_UBJSON_DEPTH:
            raise SongCorruptFileError(f"UBJSON nesting exceeds depth limit ({MAX_UBJSON_DEPTH})")
        if tag == 0x5A:  # 'Z' null
            return None
        if tag == 0x54:  # 'T' true
            return True
        if tag == 0x46:  # 'F' false
            return False
        if tag in (0x69, 0x55, 0x49, 0x6C, 0x4C):
            return self._read_int(tag)
        if tag in (0x64, 0x66):  # 'd' (or 'f' legacy alias) float32 BE
            return float(struct.unpack(">f", self._take(4))[0])
        if tag == 0x44:  # 'D' float64 BE
            return float(struct.unpack(">d", self._take(8))[0])
        if tag == 0x43:  # 'C' single ASCII char
            return bytes(self._take(1)).decode("latin-1")
        if tag in (0x53, 0x48):  # 'S' string, 'H' high-precision number string
            return self._read_string_body()
        if tag == 0x5B:  # '[' array
            return self._read_array(depth)
        if tag == 0x7B:  # '{' object
            return self._read_object(depth)
        raise SongCorruptFileError(f"Unknown UBJSON marker 0x{tag:02x} at offset {self._pos - 1}")

    def parse_root(self) -> Any:
        if self._len == 0:
            raise SongCorruptFileError("Empty UBJSON buffer")
        return self.read_value(self._read_tag(), 0)


def parse_ubjson(data: bytes) -> Any:
    """Decode a UBJSON (PreSonus ``x-format``) binary buffer into Python objects."""
    return _UbjsonReader(data).parse_root()


def _encode_int(value: int, out: bytearray) -> None:
    if 0 <= value <= 255:
        out.append(0x55)  # 'U'
        out.append(value)
    elif -128 <= value <= 127:
        out.append(0x69)  # 'i'
        out.extend(struct.pack(">b", value))
    elif -32768 <= value <= 32767:
        out.append(0x49)  # 'I'
        out.extend(struct.pack(">h", value))
    elif -(1 << 31) <= value <= (1 << 31) - 1:
        out.append(0x6C)  # 'l'
        out.extend(struct.pack(">i", value))
    elif -(1 << 63) <= value <= (1 << 63) - 1:
        out.append(0x4C)  # 'L'
        out.extend(struct.pack(">q", value))
    else:
        raise SongValidationError(f"Integer out of UBJSON int64 range: {value}")


def _encode_value(value: Any, out: bytearray, depth: int = 0) -> None:
    if depth > MAX_UBJSON_DEPTH:
        raise SongValidationError(f"UBJSON value exceeds nesting depth limit ({MAX_UBJSON_DEPTH})")
    if value is None:
        out.append(0x5A)
    elif isinstance(value, bool):
        out.append(0x54 if value else 0x46)
    elif isinstance(value, int):
        _encode_int(value, out)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise SongValidationError(f"Non-finite float cannot be encoded to UBJSON: {value!r}")
        out.append(0x44)  # 'D' float64 BE
        out.extend(struct.pack(">d", value))
    elif isinstance(value, str):
        raw = value.encode("utf-8")
        out.append(0x53)  # 'S'
        _encode_int(len(raw), out)
        out.extend(raw)
    elif isinstance(value, (list, tuple)):
        out.append(0x5B)  # '['
        for item in value:
            _encode_value(item, out, depth + 1)
        out.append(0x5D)  # ']'
    elif isinstance(value, dict):
        out.append(0x7B)  # '{'
        for k, v in value.items():
            if not isinstance(k, str):
                raise SongValidationError(f"UBJSON object keys must be str, got {type(k).__name__}")
            raw_k = k.encode("utf-8")
            _encode_int(len(raw_k), out)
            out.extend(raw_k)
            _encode_value(v, out, depth + 1)
        out.append(0x7D)  # '}'
    else:
        raise SongValidationError(f"Unsupported UBJSON value type: {type(value).__name__}")


def dump_ubjson(obj: Any) -> bytes:
    """Encode Python objects into a UBJSON (PreSonus ``x-format``) binary buffer."""
    out = bytearray()
    _encode_value(obj, out, 0)
    return bytes(out)

"""Steinberg ``.vstpreset`` binary container and PreSonus preset parsers (L1)."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import struct
from typing import Any

from .models import SongCorruptFileError, SongValidationError
from .units import format_s1_float32, gain_from_db
from .xml_codec import parse_presonus_xml, walk

VSTPRESET_MAGIC = b"VST3"
VSTPRESET_HEADER_SIZE = 48
VSTPRESET_LIST_MAGIC = b"List"
MIXTOOL_CLASS_ID = "{E4D7D911-0608-4B46-ABA3-2E345399A5AC}"
_MAX_VSTPRESET_CHUNKS = 4096


@dataclass(frozen=True, slots=True)
class VstPresetChunk:
    """One named chunk inside a Steinberg ``.vstpreset`` container."""

    chunk_id: str
    offset: int
    size: int
    data: bytes


@dataclass(frozen=True, slots=True)
class VstPreset:
    """Parsed Steinberg ``.vstpreset`` container preserving header and raw chunk layout."""

    version: int
    class_id: str
    chunks: tuple[VstPresetChunk, ...]
    raw_bytes: bytes

    def get(self, chunk_id: str) -> VstPresetChunk | None:
        for chunk in self.chunks:
            if chunk.chunk_id == chunk_id:
                return chunk
        return None

    def chunk_data(self, chunk_id: str) -> bytes | None:
        chunk = self.get(chunk_id)
        return chunk.data if chunk is not None else None

    def with_chunk(self, chunk_id: str, new_data: bytes) -> VstPreset:
        """Return a new :class:`VstPreset` with *chunk_id* replaced or appended."""
        try:
            cid_bytes = chunk_id.encode("ascii")
        except UnicodeEncodeError as exc:
            raise SongValidationError(f"VST preset chunk_id must be ASCII: {chunk_id!r}") from exc
        if len(cid_bytes) != 4:
            raise SongValidationError(f"VST preset chunk_id must be 4 ASCII chars, got {chunk_id!r}")
        replaced = False
        updated: list[tuple[str, bytes]] = []
        for ch in self.chunks:
            if ch.chunk_id == chunk_id:
                updated.append((ch.chunk_id, bytes(new_data)))
                replaced = True
            else:
                updated.append((ch.chunk_id, ch.data))
        if not replaced:
            updated.append((chunk_id, bytes(new_data)))
        rebuilt = build_vstpreset(self.class_id, updated, version=self.version)
        return parse_vstpreset(rebuilt)


def parse_vstpreset(data: bytes) -> VstPreset:
    """Parse a Steinberg ``.vstpreset`` binary buffer."""
    if len(data) < VSTPRESET_HEADER_SIZE:
        raise SongCorruptFileError(f"Truncated .vstpreset header ({len(data)} bytes)")
    if data[:4] != VSTPRESET_MAGIC:
        raise SongCorruptFileError(f"Invalid .vstpreset magic: {data[:4]!r}")
    version = int(struct.unpack_from("<i", data, 4)[0])
    class_id = data[8:40].decode("ascii", errors="replace").rstrip("\x00")
    list_offset = int(struct.unpack_from("<q", data, 40)[0])
    if list_offset < VSTPRESET_HEADER_SIZE or list_offset + 8 > len(data):
        raise SongCorruptFileError(f"Invalid .vstpreset chunk list offset: {list_offset}")
    if data[list_offset : list_offset + 4] != VSTPRESET_LIST_MAGIC:
        raise SongCorruptFileError("Missing 'List' header in .vstpreset chunk directory")
    count = int(struct.unpack_from("<i", data, list_offset + 4)[0])
    if count < 0 or count > _MAX_VSTPRESET_CHUNKS:
        raise SongCorruptFileError(f"Invalid .vstpreset chunk count: {count}")
    pos = list_offset + 8
    if pos + count * 20 > len(data):
        raise SongCorruptFileError("Truncated .vstpreset chunk directory")
    chunks: list[VstPresetChunk] = []
    for _ in range(count):
        cid = data[pos : pos + 4].decode("ascii", errors="replace")
        off, sz = struct.unpack_from("<qq", data, pos + 4)
        pos += 20
        if off < 0 or sz < 0 or off + sz > len(data):
            raise SongCorruptFileError(f"Chunk {cid!r} out of bounds ({off}..{off + sz})")
        chunks.append(VstPresetChunk(chunk_id=cid, offset=off, size=sz, data=data[off : off + sz]))
    return VstPreset(version=version, class_id=class_id, chunks=tuple(chunks), raw_bytes=bytes(data))


def build_vstpreset(
    class_id: str,
    chunks: list[tuple[str, bytes]] | tuple[tuple[str, bytes], ...],
    *,
    version: int = 1,
) -> bytes:
    """Serialize a Steinberg ``.vstpreset`` container from ``(chunk_id, payload)`` pairs."""
    try:
        cid_bytes = class_id.encode("ascii")
    except UnicodeEncodeError as exc:
        raise SongValidationError(f"VST preset class_id must be ASCII: {class_id!r}") from exc
    if len(cid_bytes) > 32:
        raise SongValidationError(f"VST preset class_id exceeds 32 ASCII bytes: {class_id!r}")
    cid_padded = cid_bytes.ljust(32, b"\x00")

    body = bytearray()
    entries: list[tuple[bytes, int, int]] = []
    for chunk_id, payload in chunks:
        try:
            cid4 = chunk_id.encode("ascii")
        except UnicodeEncodeError as exc:
            raise SongValidationError(f"VST preset chunk_id must be ASCII: {chunk_id!r}") from exc
        if len(cid4) != 4:
            raise SongValidationError(f"VST preset chunk_id must be 4 ASCII chars: {chunk_id!r}")
        offset = VSTPRESET_HEADER_SIZE + len(body)
        body.extend(payload)
        entries.append((cid4, offset, len(payload)))

    list_offset = VSTPRESET_HEADER_SIZE + len(body)
    header = VSTPRESET_MAGIC + struct.pack("<i", version) + cid_padded + struct.pack("<q", list_offset)
    directory = bytearray(VSTPRESET_LIST_MAGIC + struct.pack("<i", len(entries)))
    for cid4, offset, size in entries:
        directory.extend(cid4)
        directory.extend(struct.pack("<qq", offset, size))
    return header + bytes(body) + bytes(directory)


def _flatten_json_parameters(node: Any, prefix: str, out: dict[str, Any]) -> None:
    if isinstance(node, dict):
        if "value" in node and len(node) <= 4:
            out[prefix] = node["value"]
            return
        for k, v in node.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            _flatten_json_parameters(v, key, out)
    elif isinstance(node, (int, float, bool, str)):
        if prefix:
            out[prefix] = node


def read_preset_settings(raw: bytes) -> tuple[str, dict[str, Any]]:
    """Inspect a preset blob from ``Presets/*`` and return ``(format_name, parameters_dict)``."""
    if raw[:4] == VSTPRESET_MAGIC:
        preset = parse_vstpreset(raw)
        return "vstpreset", {
            "class_id": preset.class_id,
            "version": preset.version,
            "chunks": {ch.chunk_id: ch.size for ch in preset.chunks},
        }
    text = raw.decode("utf-8-sig", errors="replace").strip()
    if text.startswith("{"):
        try:
            doc = json.loads(text)
            params: dict[str, Any] = {}
            target = doc.get("parameters", doc) if isinstance(doc, dict) else doc
            _flatten_json_parameters(target, "", params)
            return "json", params
        except json.JSONDecodeError:
            return "unknown", {}
    if text.startswith("<"):
        try:
            root = parse_presonus_xml(text, label="preset XML")
            params_xml: dict[str, Any] = {}
            for elem in walk(root, "Attributes"):
                for k, v in elem.attrib.items():
                    if not k.startswith("{") and k != "x:id":
                        params_xml[k] = v
            return "xml", params_xml
        except SongCorruptFileError:
            return "unknown", {}
    return "binary", {"size": len(raw)}


def build_mixtool_fxpreset_bytes(
    *,
    gain_db: float = 0.0,
    invert_phase_l: bool = False,
    invert_phase_r: bool = False,
    dc_block: bool = False,
) -> bytes:
    """Build a Fender Studio Pro / Studio One ``Mixtool.fxpreset`` XML payload.

    ``gain`` is stored as linear gain (``10 ** (gain_db / 20)``) and
    ``phaseflipleft``/``phaseflipright`` toggle left/right polarity.
    """
    if not math.isfinite(gain_db) or not (-24.0 <= gain_db <= 24.0):
        raise SongValidationError(f"Mixtool gain_db must be finite in [-24.0, +24.0], got {gain_db!r}")
    gain_s = format_s1_float32(gain_from_db(gain_db))
    pl = "1" if invert_phase_l else "0"
    pr = "1" if invert_phase_r else "0"
    dc = "1" if dc_block else "0"
    xml = (
        '\ufeff<?xml version="1.0" encoding="UTF-8"?>\r\n'
        f'<AudioEffectPreset cid="{MIXTOOL_CLASS_ID}" version="1" algorithmVersion="0">\r\n'
        f'\t<Attributes x:id="ParameterData" gain="{gain_s}" dcblock="{dc}" channelflip="0" '
        f'phaseflipleft="{pl}" phaseflipright="{pr}" mstransform="0"/>\r\n'
        '\t<Attributes x:id="AlgorithmData" channelPhaseFlip="1"/>\r\n'
        "</AudioEffectPreset>\r\n"
    )
    return xml.encode("utf-8")

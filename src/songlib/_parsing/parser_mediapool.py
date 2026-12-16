"""Parser for ``Song/mediapool.xml`` audio and music clip registries (L2R)."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET

from .._core.archive import SongArchive
from .._core.models import SongCorruptFileError, SongMediaClip
from .._core.units import file_url_to_path
from .._core.xml_codec import by_xid, parse_presonus_xml, walk


def _opt_int(raw: str | None) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
        return int(val) if math.isfinite(val) else None
    except (ValueError, OverflowError):
        return None


def _opt_float(raw: str | None) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
        return val if math.isfinite(val) else None
    except ValueError:
        return None


def _parse_clip_element(elem: ET.Element) -> SongMediaClip:
    media_id = elem.attrib.get("mediaID", "")
    path_node = by_xid(elem, "path")
    if path_node is None:
        candidate_url = elem.find("Url")
        if candidate_url is not None and not candidate_url.attrib.get("url", "").startswith("media:///"):
            path_node = candidate_url
    raw_url = path_node.attrib.get("url", "") if path_node is not None else elem.attrib.get("url", "")
    data_node = by_xid(elem, "dataPath")
    data_url = data_node.attrib.get("url") if data_node is not None else None
    if data_url and data_url.startswith("media:///"):
        data_path: str | None = data_url[len("media:///") :]
    else:
        data_path = data_url

    fmt_node = by_xid(elem, "format")
    if fmt_node is None:
        fmt_node = elem.find("AudioFormat")
    sr = _opt_int(fmt_node.attrib.get("sampleRate")) if fmt_node is not None else None
    bd = _opt_int(fmt_node.attrib.get("bitDepth")) if fmt_node is not None else None
    ch = _opt_int(fmt_node.attrib.get("numChannels")) if fmt_node is not None else None
    frames = _opt_int(fmt_node.attrib.get("frameCount")) if fmt_node is not None else None
    duration = round(frames / float(sr), 6) if (frames is not None and sr and sr > 0) else None

    rec_node = by_xid(elem, "recordTime")
    recorded_at = rec_node.attrib.get("time") if rec_node is not None else None
    use_count = _opt_int(elem.attrib.get("useCount"))
    peak = _opt_float(elem.attrib.get("peak"))

    gain_env_path: str | None = None
    for gp in walk(elem, "GainEnvelopeProperties"):
        env_url_node = by_xid(gp, "envelope")
        if env_url_node is not None:
            raw_env = env_url_node.attrib.get("url", "")
            gain_env_path = raw_env[len("media:///") :] if raw_env.startswith("media:///") else (raw_env or None)
            break

    return SongMediaClip(
        media_id=media_id,
        kind=elem.tag,
        file_path=file_url_to_path(raw_url),
        raw_url=raw_url,
        data_path=data_path,
        sample_rate=sr,
        bit_depth=bd,
        channels=ch,
        frame_count=frames,
        duration_seconds=duration,
        peak=peak,
        use_count=use_count if use_count is not None else 1,
        recorded_at=recorded_at,
        gain_envelope_path=gain_env_path,
    )


def parse_mediapool(archive: SongArchive, warnings: list[str]) -> tuple[SongMediaClip, ...]:
    """Parse ``Song/mediapool.xml`` into an ordered tuple of :class:`SongMediaClip`."""
    xml_text = archive.read_text_or_none("Song/mediapool.xml")
    if not xml_text:
        return ()
    try:
        root = parse_presonus_xml(xml_text, label="Song/mediapool.xml")
    except SongCorruptFileError as exc:
        warnings.append(str(exc))
        return ()

    clips: list[SongMediaClip] = []
    seen_ids: set[str] = set()
    for elem in walk(root):
        mid = elem.attrib.get("mediaID")
        if not mid or mid in seen_ids:
            continue
        seen_ids.add(mid)
        clips.append(_parse_clip_element(elem))
    return tuple(clips)

"""Surgical URL relinking and audio media registration on ``Song/mediapool.xml`` (L3)."""

from __future__ import annotations

from collections.abc import Sequence
import math
import re
import uuid

from .._core.models import SongNotFoundError, SongValidationError
from .._core.units import file_url_to_path, format_s1_float32, path_to_file_url
from .._core.xml_codec import (
    expand_self_closing_block,
    extract_xml_attr,
    find_all_balanced_blocks,
    find_balanced_blocks,
    replace_spans,
    set_xml_attr,
    xml_escape_attr,
)
from .._writing.specs import SongClipSpec
from .document import SongBuffer

_MEDIAPOOL_ENTRY = "Song/mediapool.xml"
_URL_TAG_RE = re.compile(r'<[^>]+\burl=(?:"[^"]*"|\'[^\']*\')[^>]*/?>')


def _normalize_clip_path(path_or_url: str) -> str:
    url = path_or_url if path_or_url.startswith("file://") else path_to_file_url(path_or_url)
    return (file_url_to_path(url) or "").replace("\\", "/").lower()


def _safe_use_count(raw: str | None) -> int:
    if not raw:
        return 1
    try:
        val = float(raw)
        return max(0, int(val)) if math.isfinite(val) else 1
    except (ValueError, OverflowError):
        return 1


def _replace_clip_path_url(block: str, new_url: str) -> tuple[str, bool]:
    matches = list(_URL_TAG_RE.finditer(block))
    target: re.Match[str] | None = None
    for m in matches:
        tag = m.group(0)
        if extract_xml_attr(tag, "url") is None:
            continue
        if extract_xml_attr(tag, "x:id") == "path":
            target = m
            break
    if target is None:
        for m in matches:
            tag = m.group(0)
            raw_url = extract_xml_attr(tag, "url")
            if raw_url is None:
                continue
            xid = extract_xml_attr(tag, "x:id")
            if xid != "dataPath" and not raw_url.startswith("media:///"):
                target = m
                break
    if target is None:
        return block, False
    updated_tag = set_xml_attr(target.group(0), "url", new_url)
    return block[: target.start()] + updated_tag + block[target.end() :], True


def relink_media_clip(buf: SongBuffer, *, media_id: str, new_path: str) -> None:
    """Update the external file ``url`` attribute for *media_id* in ``Song/mediapool.xml``."""
    if not buf.has_entry(_MEDIAPOOL_ENTRY):
        raise SongNotFoundError(f"Missing {_MEDIAPOOL_ENTRY} in archive")
    xml_text = buf.read_text(_MEDIAPOOL_ENTRY)
    new_url = path_to_file_url(new_path)

    for tag in ("AudioClip", "MediaFile", "AudioFile", "Clip"):
        for start, end, open_tag in find_all_balanced_blocks(xml_text, tag):
            if extract_xml_attr(open_tag, "mediaID") != media_id:
                continue
            new_block, replaced = _replace_clip_path_url(xml_text[start:end], new_url)
            if replaced:
                buf.write_text(_MEDIAPOOL_ENTRY, replace_spans(xml_text, [(start, end, new_block)]))
                return
    raise SongNotFoundError(f"Media clip ID not found in {_MEDIAPOOL_ENTRY}: {media_id!r}")


def relink_media_prefix(buf: SongBuffer, *, old_prefix: str, new_prefix: str) -> int:
    """Rewrite all ``file://`` URLs in ``Song/mediapool.xml`` whose path starts with *old_prefix*."""
    if not buf.has_entry(_MEDIAPOOL_ENTRY):
        raise SongNotFoundError(f"Missing {_MEDIAPOOL_ENTRY} in archive")
    xml_text = buf.read_text(_MEDIAPOOL_ENTRY)
    old_norm = old_prefix.replace("\\", "/").rstrip("/")
    new_norm = new_prefix.replace("\\", "/").rstrip("/")
    count = 0

    def _repl(m: re.Match[str]) -> str:
        nonlocal count
        tag = m.group(0)
        raw_url = extract_xml_attr(tag, "url") or ""
        if not raw_url.startswith("file://"):
            return tag
        decoded = (file_url_to_path(raw_url) or "").replace("\\", "/")
        if decoded.lower().startswith(old_norm.lower() + "/") or decoded.lower() == old_norm.lower():
            tail = decoded[len(old_norm) :]
            count += 1
            return set_xml_attr(tag, "url", path_to_file_url(new_norm + tail))
        return tag

    updated = _URL_TAG_RE.sub(_repl, xml_text)
    if count:
        buf.write_text(_MEDIAPOOL_ENTRY, updated)
    return count


def _set_document_path_in_xml(xml_text: str, document_path: str) -> str:
    url = path_to_file_url(document_path)
    for s, _e, ot in find_all_balanced_blocks(xml_text, "Attributes"):
        if extract_xml_attr(ot, "x:id") == "documentPath":
            new_ot = set_xml_attr(ot, "url", url)
            return xml_text[:s] + new_ot + xml_text[s + len(ot) :]
    tag = f'\t<Attributes x:id="documentPath" type="1" url="{xml_escape_attr(url)}"/>\r\n'
    idx = xml_text.rfind("</MediaPool>")
    if idx >= 0:
        return xml_text[:idx] + tag + xml_text[idx:]
    for s, e, ot in find_balanced_blocks(xml_text, "MediaPool"):
        if ot.endswith("/>"):
            return xml_text[:s] + expand_self_closing_block(ot, tag) + xml_text[e:]
    raise SongNotFoundError(f"Missing </MediaPool> closing tag in {_MEDIAPOOL_ENTRY}")


def set_document_path(buf: SongBuffer, document_path: str) -> None:
    """Set or insert ``<Attributes x:id="documentPath" type="1" url="file:///..."/>`` in ``Song/mediapool.xml``."""
    if not buf.has_entry(_MEDIAPOOL_ENTRY):
        raise SongNotFoundError(f"Missing {_MEDIAPOOL_ENTRY} in archive")
    buf.write_text(_MEDIAPOOL_ENTRY, _set_document_path_in_xml(buf.read_text(_MEDIAPOOL_ENTRY), document_path))


def _render_audio_clip_xml(media_id: str, clip: SongClipSpec) -> str:
    url = xml_escape_attr(path_to_file_url(clip.file_path))
    peak_attr = f' peak="{format_s1_float32(clip.peak)}"' if clip.peak is not None else ""
    return (
        f'\t\t\t<AudioClip mediaID="{xml_escape_attr(media_id)}" useCount="1"{peak_attr}>\r\n'
        f'\t\t\t\t<Url x:id="path" type="1" url="{url}"/>\r\n'
        f'\t\t\t\t<Attributes x:id="format" frameCount="{clip.frame_count}" '
        f'sampleRate="{clip.sample_rate}" numChannels="{clip.channels}" bitDepth="{clip.bit_depth}"/>\r\n'
        "\t\t\t</AudioClip>\r\n"
    )


def _scan_existing_clips(
    xml_text: str, norm_path: str
) -> tuple[tuple[int, int, str, str] | None, set[str]]:
    match: tuple[int, int, str, str] | None = None
    all_ids: set[str] = set()
    for start, end, open_tag in find_all_balanced_blocks(xml_text, "AudioClip"):
        mid = extract_xml_attr(open_tag, "mediaID") or ""
        if mid:
            all_ids.add(mid)
        if match is not None:
            continue
        blk = xml_text[start:end]
        for m in _URL_TAG_RE.finditer(blk):
            tag = m.group(0)
            if extract_xml_attr(tag, "x:id") != "path":
                continue
            raw_url = extract_xml_attr(tag, "url")
            if raw_url is not None and _normalize_clip_path(raw_url) == norm_path and mid:
                match = (start, end, open_tag, mid)
                break
    return match, all_ids


def _insert_clip_into_mediapool(xml_text: str, clip_xml: str) -> str:
    for s, e, ot in find_all_balanced_blocks(xml_text, "MediaFolder"):
        if (extract_xml_attr(ot, "name") or "").lower() != "audio":
            continue
        if ot.endswith("/>"):
            repl = expand_self_closing_block(ot, clip_xml, close_indent="\t\t")
        else:
            close_idx = xml_text.rfind("</MediaFolder>", s, e)
            repl = xml_text[s:close_idx] + clip_xml + xml_text[close_idx:e]
        return xml_text[:s] + repl + xml_text[e:]

    folder_xml = f'\t\t<MediaFolder name="Audio">\r\n{clip_xml}\t\t</MediaFolder>\r\n'
    for s, e, ot in find_all_balanced_blocks(xml_text, "Attributes"):
        if extract_xml_attr(ot, "x:id") != "rootFolder":
            continue
        if ot.endswith("/>"):
            repl = expand_self_closing_block(ot, folder_xml, close_indent="\t")
        else:
            close_idx = xml_text.rfind("</Attributes>", s, e)
            repl = xml_text[s:close_idx] + folder_xml + xml_text[close_idx:e]
        return xml_text[:s] + repl + xml_text[e:]

    # Legacy flat <MediaPool> fallback
    close_mp = xml_text.rfind("</MediaPool>")
    if close_mp >= 0:
        return xml_text[:close_mp] + clip_xml + xml_text[close_mp:]
    for s, e, ot in find_balanced_blocks(xml_text, "MediaPool"):
        if ot.endswith("/>"):
            return xml_text[:s] + expand_self_closing_block(ot, clip_xml) + xml_text[e:]
    raise SongNotFoundError(f"Could not locate MediaFolder, rootFolder, or MediaPool in {_MEDIAPOOL_ENTRY}")


_EMPTY_MEDIAPOOL_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\r\n<MediaPool>\r\n'
    '\t<Attributes x:id="rootFolder">\r\n\t\t<MediaFolder name="Audio"/>\r\n'
    "\t</Attributes>\r\n</MediaPool>\r\n"
)


def _register_one_clip_in_xml(
    xml_text: str,
    clip: SongClipSpec,
    *,
    media_id: str | None = None,
) -> tuple[str, str]:
    clip.validate()
    norm_path = _normalize_clip_path(clip.file_path)
    existing, all_ids = _scan_existing_clips(xml_text, norm_path)
    if existing is not None and (media_id is None or media_id == existing[3]):
        s, _e, ot, mid = existing
        new_ot = set_xml_attr(ot, "useCount", str(_safe_use_count(extract_xml_attr(ot, "useCount")) + 1))
        return xml_text[:s] + new_ot + xml_text[s + len(ot) :], mid
    if media_id is not None and media_id in all_ids:
        raise SongValidationError(f"media_id {media_id!r} already exists for a different clip in {_MEDIAPOOL_ENTRY}")
    assigned_id = media_id or ("{" + str(uuid.uuid4()).upper() + "}")
    return _insert_clip_into_mediapool(xml_text, _render_audio_clip_xml(assigned_id, clip)), assigned_id


def stage_audio_media_xml(
    xml_text: str | None,
    clips: Sequence[SongClipSpec],
    *,
    document_path: str | None = None,
) -> tuple[str | None, list[str]]:
    """Pure in-memory registration of *clips* and optional *document_path* for atomic callers."""
    if not clips and not document_path:
        return xml_text, []
    current = xml_text if xml_text is not None else _EMPTY_MEDIAPOOL_XML
    ids: list[str] = []
    for clip in clips:
        current, mid = _register_one_clip_in_xml(current, clip)
        ids.append(mid)
    if document_path:
        current = _set_document_path_in_xml(current, document_path)
    return current, ids


def register_audio_media(
    buf: SongBuffer,
    clip: SongClipSpec,
    *,
    media_id: str | None = None,
    document_path: str | None = None,
) -> str:
    """Register *clip* in ``Song/mediapool.xml`` (reusing & bumping ``useCount`` on duplicate path)."""
    xml_text = buf.read_text(_MEDIAPOOL_ENTRY) if buf.has_entry(_MEDIAPOOL_ENTRY) else _EMPTY_MEDIAPOOL_XML
    updated, assigned_id = _register_one_clip_in_xml(xml_text, clip, media_id=media_id)
    if document_path:
        updated = _set_document_path_in_xml(updated, document_path)
    buf.write_text(_MEDIAPOOL_ENTRY, updated)
    return assigned_id
